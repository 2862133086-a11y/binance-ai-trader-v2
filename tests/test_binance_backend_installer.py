from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploy.backend_release_trust import REPLAY_SCHEMA, TRUST_SCHEMA, TrustError
from deploy.binance_backend_installer import (
    InstallError,
    _read_incoming_bundle,
    prepare_release,
)
from deploy.package_backend_release import build_bundle


def _key():
    private = Ed25519PrivateKey.from_private_bytes(b"Z" * 32)
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    key_id = hashlib.sha256(public).hexdigest()[:16]
    return private, public, key_id


def _bundle(tmp_path: Path, run_id: int = 901):
    private, public, key_id = _key()
    source = tmp_path / f"source-{run_id}"
    (source / "nested").mkdir(parents=True)
    (source / "app.py").write_text("APP = 'paper-only'\n", encoding="utf-8")
    (source / "nested" / "worker.py").write_text("WORKER = True\n", encoding="utf-8")
    private_path = tmp_path / f"signing-{run_id}.pem"
    private_path.write_bytes(private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    private_path.chmod(0o600)
    output = tmp_path / f"bundle-{run_id}.tar"
    build_bundle(source, output, "b" * 40, run_id, private_path, ["app.py", "nested"])
    trust_path = tmp_path / "trusted-keys.json"
    trust_path.write_text(
        json.dumps(
            {"schema": TRUST_SCHEMA, "keys": {key_id: public.hex()}},
            sort_keys=True,
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    trust_path.chmod(0o600)
    return output.read_bytes(), trust_path, key_id


def _roots(tmp_path: Path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    state.chmod(0o700)
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o755)
    releases.chmod(0o755)
    return state, releases


def test_prepares_signed_release_without_activating_it(tmp_path: Path):
    bundle, trust, key_id = _bundle(tmp_path)
    state, releases = _roots(tmp_path)

    result = prepare_release(
        bundle,
        trust_store=trust,
        replay_state=state,
        release_root=releases,
        expected_uid=os.getuid(),
        expected_gid=os.getgid(),
    )

    assert result == releases / ("b" * 40 + "-901")
    assert (result / "app.py").read_text(encoding="utf-8") == "APP = 'paper-only'\n"
    assert (result / "nested" / "worker.py").read_text(encoding="utf-8") == "WORKER = True\n"
    assert stat.S_IMODE((result / "app.py").stat().st_mode) == 0o644
    assert stat.S_IMODE((result / "nested").stat().st_mode) == 0o755
    assert not (releases / "current").exists()
    ledger = json.loads((state / "accepted.json").read_text(encoding="utf-8"))
    assert ledger["schema"] == REPLAY_SCHEMA
    assert ledger["accepted"][0] == {
        "key_id": key_id,
        "workflow_run_id": 901,
        "commit": "b" * 40,
    }


def test_rejects_replay_and_removes_unpublished_stage(tmp_path: Path):
    bundle, trust, _ = _bundle(tmp_path, 902)
    state, releases = _roots(tmp_path)
    kwargs = {
        "trust_store": trust,
        "replay_state": state,
        "release_root": releases,
        "expected_uid": os.getuid(),
        "expected_gid": os.getgid(),
    }
    prepare_release(bundle, **kwargs)
    with pytest.raises(TrustError, match="already consumed"):
        prepare_release(bundle, **kwargs)
    assert not list(releases.glob(".staging-*"))
    assert len(list(releases.glob("b" * 40 + "-902"))) == 1


def test_rejects_existing_release_without_consuming_run(tmp_path: Path):
    bundle, trust, _ = _bundle(tmp_path, 903)
    state, releases = _roots(tmp_path)
    target = releases / ("b" * 40 + "-903")
    target.mkdir()
    with pytest.raises(InstallError, match="already exists"):
        prepare_release(
            bundle, trust_store=trust, replay_state=state, release_root=releases,
            expected_uid=os.getuid(), expected_gid=os.getgid(),
        )
    assert not (state / "accepted.json").exists()


def test_rejects_tampered_signed_bundle(tmp_path: Path):
    bundle, trust, _ = _bundle(tmp_path, 904)
    state, releases = _roots(tmp_path)
    tampered = bundle[:-1] + bytes([bundle[-1] ^ 1])
    with pytest.raises(TrustError, match="signature"):
        prepare_release(
            tampered, trust_store=trust, replay_state=state, release_root=releases,
            expected_uid=os.getuid(), expected_gid=os.getgid(),
        )
    assert not list(releases.iterdir())


def test_incoming_file_requires_exact_owner_mode_and_single_link(tmp_path: Path):
    incoming = tmp_path / "incoming"
    incoming.mkdir(mode=0o700)
    incoming.chmod(0o700)
    bundle, _, _ = _bundle(tmp_path, 905)
    path = incoming / "bundle.tar"
    path.write_bytes(bundle)
    path.chmod(0o644)
    with pytest.raises(InstallError, match="identity or size"):
        _read_incoming_bundle(incoming, expected_uid=os.getuid(), expected_gid=os.getgid())

    path.chmod(0o600)
    alias = incoming / "hardlink"
    os.link(path, alias)
    with pytest.raises(InstallError, match="identity or size"):
        _read_incoming_bundle(incoming, expected_uid=os.getuid(), expected_gid=os.getgid())


def test_incoming_bundle_rejects_symlinked_file_and_directory(tmp_path: Path):
    incoming = tmp_path / "incoming"
    incoming.mkdir(mode=0o700)
    incoming.chmod(0o700)
    actual = tmp_path / "actual"
    actual.write_bytes(b"not a bundle")
    (incoming / "bundle.tar").symlink_to(actual)
    with pytest.raises(OSError):
        _read_incoming_bundle(incoming, expected_uid=os.getuid(), expected_gid=os.getgid())

    alias = tmp_path / "incoming-alias"
    alias.symlink_to(incoming, target_is_directory=True)
    with pytest.raises(OSError):
        _read_incoming_bundle(alias, expected_uid=os.getuid(), expected_gid=os.getgid())


def test_release_root_must_be_real_root_owned_style_directory(tmp_path: Path):
    bundle, trust, _ = _bundle(tmp_path, 906)
    state, releases = _roots(tmp_path)
    alias = tmp_path / "release-alias"
    alias.symlink_to(releases, target_is_directory=True)
    with pytest.raises(OSError):
        prepare_release(
            bundle, trust_store=trust, replay_state=state, release_root=alias,
            expected_uid=os.getuid(), expected_gid=os.getgid(),
        )
