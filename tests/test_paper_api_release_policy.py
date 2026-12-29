from __future__ import annotations

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploy.package_backend_release import build_bundle
from deploy.package_paper_api_release import build_paper_api_bundle
from deploy.paper_api_release_policy import (
    CLOSURE_PATH,
    PaperAPIReleaseError,
    verify_paper_api_bundle,
)


def _keys(tmp_path: Path):
    private = Ed25519PrivateKey.generate()
    private_path = tmp_path / "signing.pem"
    private_path.write_bytes(private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    private_path.chmod(0o600)
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return private_path, public


def _source_tree(root: Path):
    path = root / "backend/api/server.py"
    path.parent.mkdir(parents=True)
    path.write_text("VALUE = 1\n", encoding="utf-8")
    return path


def test_paper_api_builder_signs_exact_import_closure(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _source_tree(root)
    key_path, public = _keys(tmp_path)
    bundle = tmp_path / "paper-api.tar"
    build_paper_api_bundle(root, bundle, "a" * 40, 77, key_path)
    assert not (root / CLOSURE_PATH).exists()
    verified = verify_paper_api_bundle(
        bundle.read_bytes(), public, expected_commit="a" * 40, expected_run_id=77
    )
    assert verified.manifest["commit"] == "a" * 40
    assert verified.manifest["workflow_run_id"] == 77
    assert {item.path for item in verified.files} == {
        "backend/api/server.py", CLOSURE_PATH
    }


def test_rejects_commit_or_run_identity_mismatch(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _source_tree(root)
    key_path, public = _keys(tmp_path)
    bundle = tmp_path / "paper-api.tar"
    build_paper_api_bundle(root, bundle, "b" * 40, 78, key_path)
    with pytest.raises(PaperAPIReleaseError, match="commit"):
        verify_paper_api_bundle(bundle.read_bytes(), public, expected_commit="c" * 40)
    with pytest.raises(PaperAPIReleaseError, match="run ID"):
        verify_paper_api_bundle(bundle.read_bytes(), public, expected_run_id=79)


def test_rejects_signed_bundle_with_extra_non_allowlisted_file(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    source = _source_tree(root)
    (root / "README.md").write_text("not runtime code\n", encoding="utf-8")
    closure_path = root / CLOSURE_PATH
    closure_path.parent.mkdir(parents=True)
    closure_path.write_text(json.dumps({
        "schema": "paper-api-python-import-closure-v1",
        "entrypoint": "backend/api/server.py",
        "file_count": 1,
        "total_bytes": source.stat().st_size,
        "files": [{
            "path": "backend/api/server.py",
            "size": source.stat().st_size,
            "sha256": __import__("hashlib").sha256(source.read_bytes()).hexdigest(),
        }],
    }, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    key_path, public = _keys(tmp_path)
    bundle = tmp_path / "extra.tar"
    build_bundle(
        root, bundle, "d" * 40, 80, key_path,
        ["backend/api/server.py", "README.md", CLOSURE_PATH],
    )
    with pytest.raises(PaperAPIReleaseError, match="exactly match"):
        verify_paper_api_bundle(bundle.read_bytes(), public)


def test_rejects_non_python_file_even_when_manifest_is_signed(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    source = _source_tree(root)
    extra = root / "backend/api/config.json"
    extra.write_text("{}", encoding="utf-8")
    closure_path = root / CLOSURE_PATH
    closure_path.parent.mkdir(parents=True)
    import hashlib
    closure_path.write_text(json.dumps({
        "schema": "paper-api-python-import-closure-v1",
        "entrypoint": "backend/api/server.py",
        "file_count": 2,
        "total_bytes": source.stat().st_size + extra.stat().st_size,
        "files": [
            {"path": "backend/api/config.json", "size": extra.stat().st_size,
             "sha256": hashlib.sha256(extra.read_bytes()).hexdigest()},
            {"path": "backend/api/server.py", "size": source.stat().st_size,
             "sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
        ],
    }, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    key_path, public = _keys(tmp_path)
    bundle = tmp_path / "non-python.tar"
    build_bundle(
        root, bundle, "e" * 40, 81, key_path,
        ["backend/api/server.py", "backend/api/config.json", CLOSURE_PATH],
    )
    with pytest.raises(PaperAPIReleaseError, match="allowlist"):
        verify_paper_api_bundle(bundle.read_bytes(), public)


def test_rejects_modified_signed_closure_inventory(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _source_tree(root)
    key_path, public = _keys(tmp_path)
    bundle = tmp_path / "paper-api.tar"
    build_paper_api_bundle(root, bundle, "f" * 40, 82, key_path)
    # A different signing key cannot validate the bundle.
    _, wrong_public = _keys(tmp_path)
    with pytest.raises(PaperAPIReleaseError):
        verify_paper_api_bundle(bundle.read_bytes(), wrong_public)
