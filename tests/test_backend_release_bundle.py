from __future__ import annotations

import hashlib
import io
import json
import tarfile

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploy.backend_release_bundle import (
    BundleError,
    CONTRACT,
    canonical_json,
    MAX_ARTIFACT,
    _read_tar_members,
    verify_bundle,
)

PRIVATE_KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
PUBLIC_KEY = PRIVATE_KEY.public_key().public_bytes(
    encoding=serialization.Encoding.Raw,
    format=serialization.PublicFormat.Raw,
)


def make_tar(entries, mode="w"):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode=mode, format=tarfile.USTAR_FORMAT) as archive:
        for name, content, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "file":
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = content.decode()
                archive.addfile(info)
    return output.getvalue()


def make_bundle(*, files=None, signature=None, manifest_override=None):
    files = files or {"backend/__init__.py": b"# safe\n"}
    artifact = make_tar([(name, data, "file") for name, data in files.items()], "w:gz")
    inventory = [
        {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for name, data in sorted(files.items())
    ]
    manifest = {
        "schema": CONTRACT,
        "commit": "a" * 40,
        "workflow_run_id": 123,
        "built_at": "2026-12-28T00:00:00Z",
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
        "file_count": len(inventory),
        "total_bytes": sum(len(data) for data in files.values()),
        "files": inventory,
    }
    if manifest_override:
        manifest.update(manifest_override)
    manifest_bytes = canonical_json(manifest)
    signature = signature if signature is not None else PRIVATE_KEY.sign(manifest_bytes)
    return make_tar([
        ("manifest.json", manifest_bytes, "file"),
        ("manifest.sig", signature, "file"),
        ("backend.tar.gz", artifact, "file"),
    ])


def test_accepts_valid_signed_bundle_and_returns_inventory():
    result = verify_bundle(make_bundle(), PUBLIC_KEY)
    assert result.manifest["commit"] == "a" * 40
    assert result.files[0].path == "backend/__init__.py"


def test_rejects_invalid_signature_before_parsing_manifest():
    with pytest.raises(BundleError, match="signature"):
        verify_bundle(make_bundle(signature=b"X" * 64), PUBLIC_KEY)


def test_rejects_artifact_digest_mismatch():
    bundle = make_bundle(manifest_override={"artifact_sha256": "0" * 64})
    with pytest.raises(BundleError, match="digest mismatch"):
        verify_bundle(bundle, PUBLIC_KEY)


def test_rejects_noncanonical_manifest():
    valid = make_bundle()
    outer = {}
    with tarfile.open(fileobj=io.BytesIO(valid), mode="r:") as archive:
        outer = {m.name: archive.extractfile(m).read() for m in archive.getmembers() if m.isfile()}
    manifest = json.loads(outer["manifest.json"])
    outer["manifest.json"] = json.dumps(manifest, indent=2).encode()
    outer["manifest.sig"] = PRIVATE_KEY.sign(outer["manifest.json"])
    rebuilt = make_tar([(name, value, "file") for name, value in outer.items()])
    with pytest.raises(BundleError, match="canonical"):
        verify_bundle(rebuilt, PUBLIC_KEY)


@pytest.mark.parametrize("bad_name", ["../escape.py", "/absolute.py", "a\\b.py", "C:/drive.py"])
def test_rejects_unsafe_archive_paths(bad_name):
    artifact = make_tar([(bad_name, b"x", "file")], "w:gz")
    files = {bad_name: b"x"}
    manifest = {
        "schema": CONTRACT, "commit": "a" * 40, "workflow_run_id": 1,
        "built_at": "2026-12-28T00:00:00Z",
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
        "file_count": 1, "total_bytes": 1,
        "files": [{"path": bad_name, "size": 1, "sha256": hashlib.sha256(b"x").hexdigest()}],
    }
    bundle = make_tar([
        ("manifest.json", canonical_json(manifest), "file"),
        ("manifest.sig", PRIVATE_KEY.sign(canonical_json(manifest)), "file"),
        ("backend.tar.gz", artifact, "file"),
    ])
    with pytest.raises(BundleError):
        verify_bundle(bundle, PUBLIC_KEY)


def test_rejects_symlink_inside_artifact():
    artifact = make_tar([("backend/link", b"/etc/passwd", "symlink")], "w:gz")
    manifest = {
        "schema": CONTRACT, "commit": "a" * 40, "workflow_run_id": 1,
        "built_at": "2026-12-28T00:00:00Z",
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
        "file_count": 0, "total_bytes": 0, "files": [],
    }
    bundle = make_tar([
        ("manifest.json", canonical_json(manifest), "file"),
        ("manifest.sig", PRIVATE_KEY.sign(canonical_json(manifest)), "file"),
        ("backend.tar.gz", artifact, "file"),
    ])
    with pytest.raises(BundleError, match="non-regular"):
        verify_bundle(bundle, PUBLIC_KEY)


def test_rejects_bool_as_workflow_run_id():
    with pytest.raises(BundleError, match="workflow run"):
        verify_bundle(make_bundle(manifest_override={"workflow_run_id": True}), PUBLIC_KEY)


def test_rejects_duplicate_manifest_inventory_path():
    bundle = make_bundle(manifest_override={"files": [
        {"path": "backend/__init__.py", "size": 7, "sha256": hashlib.sha256(b"# safe\n").hexdigest()},
        {"path": "backend/__init__.py", "size": 7, "sha256": hashlib.sha256(b"# safe\n").hexdigest()},
    ], "file_count": 2})
    with pytest.raises(BundleError):
        verify_bundle(bundle, PUBLIC_KEY)


def test_rejects_gzip_expansion_before_unbounded_read(monkeypatch):
    import deploy.backend_release_bundle as verifier

    expanded = make_tar([("backend/data.txt", b"A" * 4096, "file")], "w")
    compressed = __import__("gzip").compress(expanded)
    monkeypatch.setattr(verifier, "MAX_INNER_TAR_BYTES", 1024)
    with pytest.raises(BundleError, match="decompressed archive size"):
        verifier._read_tar_members(compressed, compressed=True, allowed_count=10)


def test_rejects_directory_entry_in_outer_envelope():
    valid = make_bundle()
    outer = {}
    with tarfile.open(fileobj=io.BytesIO(valid), mode="r:") as archive:
        outer = {m.name: archive.extractfile(m).read() for m in archive.getmembers() if m.isfile()}
    entries = [(name, value, "file") for name, value in list(outer.items())[:2]]
    entries.append(("unexpected/", b"", "dir"))
    with pytest.raises(BundleError, match="directory"):
        verify_bundle(make_tar(entries), PUBLIC_KEY)


def test_rejects_file_count_float():
    with pytest.raises(BundleError, match="file count"):
        verify_bundle(make_bundle(manifest_override={"file_count": 1.0}), PUBLIC_KEY)


def test_rejects_file_directory_collision():
    artifact = make_tar([
        ("backend", b"file", "file"),
        ("backend/module.py", b"child", "file"),
    ], "w:gz")
    manifest = {
        "schema": CONTRACT, "commit": "a" * 40, "workflow_run_id": 1,
        "built_at": "2026-12-28T00:00:00Z",
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
        "file_count": 2, "total_bytes": 9,
        "files": [
            {"path": "backend", "size": 4, "sha256": hashlib.sha256(b"file").hexdigest()},
            {"path": "backend/module.py", "size": 5, "sha256": hashlib.sha256(b"child").hexdigest()},
        ],
    }
    bundle = make_tar([
        ("manifest.json", canonical_json(manifest), "file"),
        ("manifest.sig", PRIVATE_KEY.sign(canonical_json(manifest)), "file"),
        ("backend.tar.gz", artifact, "file"),
    ])
    with pytest.raises(BundleError, match="collision"):
        verify_bundle(bundle, PUBLIC_KEY)


def test_outer_envelope_uses_artifact_specific_size_limit():
    payload = b"Z" * (16 * 1024 * 1024 + 1)
    envelope = make_tar([("backend.tar.gz", payload, "file")])
    with pytest.raises(BundleError, match="file size limit"):
        _read_tar_members(envelope, compressed=False, allowed_count=1, allow_directories=False)
    parsed = _read_tar_members(
        envelope, compressed=False, allowed_count=1, allow_directories=False,
        max_file_bytes=MAX_ARTIFACT,
    )
    assert len(parsed["backend.tar.gz"]) == len(payload)
