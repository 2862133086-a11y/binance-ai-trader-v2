from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploy.backend_release_trust import (
    REPLAY_SCHEMA,
    TRUST_SCHEMA,
    TrustError,
    claim_release_once,
    load_trusted_keys,
    verify_and_claim,
    verify_with_trusted_keys,
)
from deploy.package_backend_release import build_bundle


def _key(seed: int):
    private = Ed25519PrivateKey.from_private_bytes(bytes([seed]) * 32)
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    key_id = hashlib.sha256(public).hexdigest()[:16]
    return private, public, key_id


def _keyring(path: Path, entries: dict[str, bytes]):
    document = {
        "schema": TRUST_SCHEMA,
        "keys": {key_id: public.hex() for key_id, public in sorted(entries.items())},
    }
    path.write_text(json.dumps(document, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    path.chmod(0o600)


def _bundle(tmp_path: Path, private, run_id: int = 8123) -> bytes:
    root = tmp_path / f"source-{run_id}"
    root.mkdir()
    (root / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    key_path = tmp_path / f"signing-{run_id}.pem"
    key_path.write_bytes(private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ))
    key_path.chmod(0o600)
    output = tmp_path / f"bundle-{run_id}.tar"
    build_bundle(root, output, "a" * 40, run_id, key_path, ["module.py"])
    return output.read_bytes()


def _state_dir(path: Path):
    path.mkdir(mode=0o700)
    path.chmod(0o700)


def test_loads_root_owned_style_keyring_and_supports_rotation(tmp_path: Path):
    old_private, old_public, old_id = _key(1)
    new_private, new_public, new_id = _key(2)
    path = tmp_path / "trusted-keys.json"
    _keyring(path, {old_id: old_public, new_id: new_public})

    loaded = load_trusted_keys(path, expected_uid=os.getuid())

    assert loaded == {old_id: old_public, new_id: new_public}
    old_bundle = _bundle(tmp_path, old_private, 1)
    new_bundle = _bundle(tmp_path, new_private, 2)
    assert verify_with_trusted_keys(old_bundle, loaded)[0] == old_id
    assert verify_with_trusted_keys(new_bundle, loaded)[0] == new_id


def test_rejects_keyring_with_broad_permissions_or_symlink(tmp_path: Path):
    _, public, key_id = _key(3)
    path = tmp_path / "trusted.json"
    _keyring(path, {key_id: public})
    path.chmod(0o644)
    with pytest.raises(TrustError, match="ownership|mode"):
        load_trusted_keys(path, expected_uid=os.getuid())

    path.chmod(0o600)
    alias = tmp_path / "alias.json"
    alias.symlink_to(path)
    with pytest.raises(TrustError, match="cannot be read"):
        load_trusted_keys(alias, expected_uid=os.getuid())


def test_rejects_noncanonical_keyring_and_key_id_mismatch(tmp_path: Path):
    _, public, key_id = _key(4)
    path = tmp_path / "trusted.json"
    path.write_text(json.dumps({"schema": TRUST_SCHEMA, "keys": {key_id: public.hex()}}, indent=2), encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(TrustError, match="canonical"):
        load_trusted_keys(path, expected_uid=os.getuid())

    _keyring(path, {"0" * 16: public})
    with pytest.raises(TrustError, match="mismatch"):
        load_trusted_keys(path, expected_uid=os.getuid())


def test_rejects_unknown_signing_key(tmp_path: Path):
    trusted_private, trusted_public, trusted_id = _key(5)
    attacker_private, _, _ = _key(6)
    bundle = _bundle(tmp_path, attacker_private, 50)
    with pytest.raises(TrustError, match="signature"):
        verify_with_trusted_keys(bundle, {trusted_id: trusted_public})


def test_claims_run_once_and_rejects_replay(tmp_path: Path):
    state = tmp_path / "state"
    _state_dir(state)
    kwargs = {"key_id": "1" * 16, "workflow_run_id": 100, "commit": "a" * 40, "expected_uid": os.getuid()}
    claim_release_once(state, **kwargs)
    ledger = json.loads((state / "accepted.json").read_text(encoding="utf-8"))
    assert ledger == {
        "schema": REPLAY_SCHEMA,
        "accepted": [{"key_id": "1" * 16, "workflow_run_id": 100, "commit": "a" * 40}],
    }
    with pytest.raises(TrustError, match="already consumed"):
        claim_release_once(state, **{**kwargs, "commit": "b" * 40})


def test_rejects_replay_directory_with_unsafe_mode_or_symlink(tmp_path: Path):
    real = tmp_path / "state"
    _state_dir(real)
    real.chmod(0o755)
    with pytest.raises(TrustError, match="directory"):
        claim_release_once(real, key_id="1" * 16, workflow_run_id=1, commit="a" * 40, expected_uid=os.getuid())

    real.chmod(0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises(OSError):
        claim_release_once(alias, key_id="1" * 16, workflow_run_id=1, commit="a" * 40, expected_uid=os.getuid())


def test_fails_closed_on_corrupt_replay_ledger(tmp_path: Path):
    state = tmp_path / "state"
    _state_dir(state)
    (state / "accepted.json").write_text("{broken", encoding="utf-8")
    (state / "accepted.json").chmod(0o600)
    with pytest.raises(TrustError, match="corrupt"):
        claim_release_once(state, key_id="1" * 16, workflow_run_id=2, commit="a" * 40, expected_uid=os.getuid())


def test_verify_and_claim_verifies_then_consumes_run_id(tmp_path: Path):
    private, public, key_id = _key(7)
    trust_path = tmp_path / "trusted.json"
    _keyring(trust_path, {key_id: public})
    state = tmp_path / "state"
    _state_dir(state)
    bundle = _bundle(tmp_path, private, 700)

    verified = verify_and_claim(
        bundle, trust_store=trust_path, replay_state=state, expected_uid=os.getuid()
    )
    assert verified.manifest["workflow_run_id"] == 700
    with pytest.raises(TrustError, match="already consumed"):
        verify_and_claim(
            bundle, trust_store=trust_path, replay_state=state, expected_uid=os.getuid()
        )


def test_refuses_replay_ledger_capacity(tmp_path: Path, monkeypatch):
    import deploy.backend_release_trust as trust

    state = tmp_path / "state"
    _state_dir(state)
    monkeypatch.setattr(trust, "MAX_REPLAY_ENTRIES", 0)
    with pytest.raises(TrustError, match="capacity"):
        claim_release_once(state, key_id="1" * 16, workflow_run_id=3, commit="a" * 40, expected_uid=os.getuid())
