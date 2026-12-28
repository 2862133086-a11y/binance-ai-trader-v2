"""Static security regression tests for the isolated altcoin deploy channel."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def assignment_values(path, name):
    tree = ast.parse(source(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"missing assignment {name} in {path}")


def test_packager_and_installer_share_the_exact_approved_file_allowlist():
    packaged = set(assignment_values("deploy/package_altcoin_research_release.py", "FILES"))
    installed = assignment_values("deploy/binance_altcoin_research_installer.py", "EXPECTED")
    assert packaged == installed
    assert len(packaged) == 15
    assert all(path.startswith("backend/") and path.endswith(".py") for path in packaged)


def test_installer_has_one_fixed_service_and_no_general_command_execution():
    path = "deploy/binance_altcoin_research_installer.py"
    text = source(path)
    tree = ast.parse(text)
    service = assignment_values(path, "SERVICE")
    assert service == "binance-altcoin-research.service"
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run":
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
                assert not any(keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True for keyword in node.keywords)
                if node.args and isinstance(node.args[0], ast.List):
                    values = [item.value if isinstance(item, ast.Constant) else None for item in node.args[0].elts]
                    if values and values[0] == "/usr/bin/systemctl":
                        assert len(node.args[0].elts) in {3, 4, 6}
                        assert isinstance(node.args[0].elts[1], ast.Constant)
                        assert node.args[0].elts[1].value in {"stop", "restart", "is-active", "reset-failed", "show"}
                        assert isinstance(node.args[0].elts[-1], ast.Name)
                        assert node.args[0].elts[-1].id == "SERVICE"
    assert "renameat2" in text
    assert "os.chmod(stage_backend, 0o750)" in text
    assert "len(signature) != 64" in text
    assert "fcntl.flock" in text
    assert "tempfile.mkstemp(prefix=\"last-run-id.\"" in text
    assert "daemon-reload" not in text
    assert "/etc/systemd/system" not in text
    assert "Caddyfile" not in text


def test_installer_resets_only_altcoin_service_start_limit_before_each_restart():
    tree = ast.parse(source("deploy/binance_altcoin_research_installer.py"))
    helper = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "restart_service")
    operations = []
    for node in ast.walk(helper):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run":
            command = node.args[0]
            assert isinstance(command, ast.List) and len(command.elts) == 3
            assert isinstance(command.elts[0], ast.Constant) and command.elts[0].value == "/usr/bin/systemctl"
            assert isinstance(command.elts[1], ast.Constant)
            assert isinstance(command.elts[2], ast.Name) and command.elts[2].id == "SERVICE"
            operations.append(command.elts[1].value)
    assert operations == ["reset-failed", "restart"]
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "restart_service"]
    assert len(calls) == 2  # new release activation and rollback recovery


def test_installer_recovers_only_from_start_limit_hit_without_restarting_old_unfiltered_code():
    text = source("deploy/binance_altcoin_research_installer.py")
    assert 'service_result.stdout.strip() != "start-limit-hit"' in text
    assert "service_was_active = subprocess.run" in text
    assert "if service_was_active:" in text
    assert "needs_restart = service_was_active and (stopped or swapped)" in text
    normalized_text = " ".join(text.split())
    assert "Do not" in normalized_text
    assert "bring the old, unfiltered scanner back after a failed attempt." in normalized_text
    assert '["/usr/bin/systemctl", "show", "-p", "Result", "--value", SERVICE]' in text


def test_receiver_is_forced_to_one_exact_command_and_one_fixed_installer():
    text = source("scripts/binance_altcoin_research_receiver.py")
    assert 'EXPECTED_COMMAND = "deploy-altcoin-research"' in text
    assert 'INSTALLER = "/usr/local/sbin/binance-altcoin-research-install"' in text
    assert 'os.environ.get("SSH_ORIGINAL_COMMAND", "") != EXPECTED_COMMAND' in text
    assert '["/usr/bin/sudo", "-n", INSTALLER]' in text
    assert "shell=True" not in text


def test_bootstrap_is_pinned_and_does_not_edit_shared_ssh_or_system_configuration():
    text = source("scripts/bootstrap-vps-altcoin-research-deploy.sh")
    assert "EXPECTED_RECEIVER_GIT_BLOB=" in text
    assert "EXPECTED_INSTALLER_GIT_BLOB=" in text
    assert "sshd_config" not in text or "未修改sshd_config" in text
    assert "/etc/sudoers " not in text
    assert "systemctl restart" not in text
    assert "systemctl daemon-reload" not in text
    assert "/etc/sudoers.d/altcoin-research-deploy" in text


def test_deployment_workflow_is_manual_protected_and_uses_strict_host_pinning():
    text = source(".github/workflows/vps-altcoin-research-deploy.yml")
    assert "workflow_dispatch:" in text
    assert "environment: vps-altcoin-deploy" in text
    assert "github.ref == 'refs/heads/main'" in text
    assert "StrictHostKeyChecking=yes" in text
    assert "ALTCOIN_SIGNING_PRIVATE_KEY_B64" in text
    assert "ALTCOIN_DEPLOY_SSH_PRIVATE_KEY" in text
    assert "deploy-altcoin-research" in text


def test_signed_release_builder_emits_a_verifiable_bounded_exact_bundle(tmp_path):
    import json
    import subprocess
    import tarfile

    key = tmp_path / "release-private.pem"
    public = tmp_path / "release-public.pem"
    output = tmp_path / "release"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key)],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(public)],
        check=True, capture_output=True,
    )
    subprocess.run(
        [
            "python",
            str(ROOT / "deploy/package_altcoin_research_release.py"),
            "--commit", "a" * 40,
            "--run-id", "123",
            "--signing-key", str(key),
            "--output", str(output),
        ],
        check=True, capture_output=True, timeout=30,
    )
    manifest_bytes = (output / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    assert manifest_bytes == (json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
    assert manifest["schema"] == "altcoin-research-release-v1"
    assert manifest["workflow_run_id"] == 123
    assert manifest["file_count"] == 15
    subprocess.run(
        [
            "openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(public),
            "-rawin", "-in", str(output / "manifest.json"),
            "-sigfile", str(output / "manifest.sig"),
        ],
        check=True, capture_output=True,
    )
    with tarfile.open(output / "research.tar.gz", "r:gz") as archive:
        members = archive.getmembers()
        assert len(members) == 15
        assert all(member.isfile() and not member.issym() and not member.islnk() for member in members)
        assert {member.name for member in members} == {item["path"] for item in manifest["files"]}


def test_installer_atomic_backend_exchange_and_snapshot_gate(tmp_path):
    import importlib.util
    import json
    import time

    path = ROOT / "deploy/binance_altcoin_research_installer.py"
    spec = importlib.util.spec_from_file_location("altcoin_deploy_installer_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    old = tmp_path / "backend-old"
    new = tmp_path / "backend-new"
    old.mkdir()
    new.mkdir()
    (old / "version").write_text("old", encoding="utf-8")
    (new / "version").write_text("new", encoding="utf-8")
    module.exchange_directories(old, new)
    assert (old / "version").read_text(encoding="utf-8") == "new"
    assert (new / "version").read_text(encoding="utf-8") == "old"

    snapshot = tmp_path / "snapshot.json"
    valid = {
        "schema_version": 2,
        "research_only": True,
        "trading_enabled": False,
        "status": "success",
        "scanned": 3,
        "results": [
            {"symbol": "AAAUSDT", "underlying_type": "COIN", "anomaly_score": 90},
            {"symbol": "BBBUSDT", "underlying_type": "COIN", "anomaly_score": 50},
            {"symbol": "CCCUSDT", "underlying_type": "COIN", "anomaly_score": None},
        ],
    }
    snapshot.write_text(json.dumps(valid), encoding="utf-8")
    now = time.time()
    import os
    os.utime(snapshot, (now, now))
    assert module.valid_snapshot(snapshot, now - 1)
    valid["results"].reverse()
    snapshot.write_text(json.dumps(valid), encoding="utf-8")
    os.utime(snapshot, (now, now))
    assert not module.valid_snapshot(snapshot, now - 1)


def test_snapshot_validator_rejects_non_coin_and_missing_underlying_type(tmp_path):
    import importlib.util
    import json
    import os
    import time

    path = ROOT / "deploy/binance_altcoin_research_installer.py"
    spec = importlib.util.spec_from_file_location("altcoin_deploy_coin_gate_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    snapshot = tmp_path / "snapshot.json"
    base = {
        "schema_version": 2, "research_only": True, "trading_enabled": False,
        "status": "success", "scanned": 1,
        "results": [{"symbol": "MSTRUSDT", "underlying_type": "EQUITY", "anomaly_score": 90}],
    }
    snapshot.write_text(json.dumps(base), encoding="utf-8")
    now = time.time()
    os.utime(snapshot, (now, now))
    assert not module.valid_snapshot(snapshot, now - 1)
    base["results"][0].pop("underlying_type")
    snapshot.write_text(json.dumps(base), encoding="utf-8")
    os.utime(snapshot, (now, now))
    assert not module.valid_snapshot(snapshot, now - 1)


def test_snapshot_validator_rejects_symlink_without_following_target(tmp_path):
    import importlib.util
    import json
    import os
    import time

    path = ROOT / "deploy/binance_altcoin_research_installer.py"
    spec = importlib.util.spec_from_file_location("altcoin_deploy_installer_symlink_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    target = tmp_path / "target.json"
    target.write_text(json.dumps({
        "schema_version": 2, "research_only": True, "trading_enabled": False,
        "status": "success", "scanned": 1,
        "results": [{"symbol": "DOGEUSDT", "underlying_type": "COIN", "anomaly_score": 1}],
    }), encoding="utf-8")
    link = tmp_path / "snapshot.json"
    link.symlink_to(target)
    try:
        assert not module.valid_snapshot(link, time.time() - 1)
    except OSError:
        # O_NOFOLLOW may report ELOOP; that is a fail-closed result.
        pass


def test_snapshot_validator_reads_a_bounded_regular_file(tmp_path):
    import importlib.util
    import json
    import os
    import time

    path = ROOT / "deploy/binance_altcoin_research_installer.py"
    spec = importlib.util.spec_from_file_location("altcoin_deploy_installer_bounded_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps({
        "schema_version": 2, "research_only": True, "trading_enabled": False,
        "status": "success", "scanned": 1,
        "results": [{"symbol": "DOGEUSDT", "underlying_type": "COIN", "anomaly_score": 1}],
    }), encoding="utf-8")
    now = time.time()
    os.utime(snapshot, (now, now))
    assert module.valid_snapshot(snapshot, now - 1)


def _receiver_transfer(entries):
    import io
    import tarfile

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:") as archive:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_receiver_accepts_only_the_three_bounded_release_files(tmp_path, monkeypatch):
    import importlib.util
    import os
    from types import SimpleNamespace

    path = ROOT / "scripts/binance_altcoin_research_receiver.py"
    spec = importlib.util.spec_from_file_location("altcoin_receiver_valid_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    incoming = tmp_path / "incoming"
    incoming.mkdir(mode=0o700)
    os.chmod(incoming, 0o700)
    monkeypatch.setattr(module, "INCOMING", incoming)
    monkeypatch.setattr(module, "OUTER", incoming / "transfer.tar.gz")
    monkeypatch.setattr(module.pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=os.geteuid(), pw_gid=os.getegid()))
    calls = []
    monkeypatch.setattr(module.subprocess, "run", lambda *args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace(returncode=0))
    payload = _receiver_transfer([
        ("manifest.json", b"{}"),
        ("manifest.sig", b"x" * 64),
        ("research.tar.gz", b"archive"),
    ])
    assert module.receive(__import__("io").BytesIO(payload)) == 0
    assert len(calls) == 1
    assert calls[0][0][0] == ["/usr/bin/sudo", "-n", module.INSTALLER]
    assert list(incoming.iterdir()) == []


def test_receiver_rejects_unexpected_or_traversal_entries_before_installer(tmp_path, monkeypatch):
    import importlib.util
    import io
    import os
    from types import SimpleNamespace

    path = ROOT / "scripts/binance_altcoin_research_receiver.py"
    spec = importlib.util.spec_from_file_location("altcoin_receiver_traversal_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    incoming = tmp_path / "incoming"
    incoming.mkdir(mode=0o700)
    os.chmod(incoming, 0o700)
    monkeypatch.setattr(module, "INCOMING", incoming)
    monkeypatch.setattr(module, "OUTER", incoming / "transfer.tar.gz")
    monkeypatch.setattr(module.pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=os.geteuid(), pw_gid=os.getegid()))
    calls = []
    monkeypatch.setattr(module.subprocess, "run", lambda *args, **kwargs: calls.append(args) or SimpleNamespace(returncode=0))
    payload = _receiver_transfer([
        ("manifest.json", b"{}"),
        ("manifest.sig", b"x" * 64),
        ("../escape", b"no"),
    ])
    import pytest
    with pytest.raises(RuntimeError):
        module.receive(io.BytesIO(payload))
    assert calls == []
    assert list(incoming.iterdir()) == []


def test_replay_state_is_read_only_after_deployment_lock_is_acquired():
    text = source("deploy/binance_altcoin_research_installer.py")
    assert text.index("fcntl.flock") < text.index("previous_run = int(LAST_RUN.read_text")


def test_bootstrap_verifies_the_existing_research_unit_before_installing():
    text = source("scripts/bootstrap-vps-altcoin-research-deploy.sh")
    assert 'systemctl is-active --quiet "$SERVICE"' in text
    assert 'systemctl show -p User --value "$SERVICE"' in text
    assert 'systemctl show -p Group --value "$SERVICE"' in text
    assert 'systemctl show -p WorkingDirectory --value "$SERVICE"' in text
    assert 'systemctl show -p DropInPaths --value "$SERVICE"' in text
    assert 'systemctl show -p ExecStart --value "$SERVICE"' in text
    assert 'systemctl show -p ProtectSystem --value "$SERVICE"' in text


def test_bootstrap_prevalidates_sudoers_and_rolls_back_partial_initialization():
    text = source("scripts/bootstrap-vps-altcoin-research-deploy.sh")
    assert text.index('visudo -cf "$SUDOERS_TMP"') < text.index('groupadd --system altcoin-deploy')
    assert 'trap cleanup_bootstrap EXIT' in text
    assert 'GROUP_CREATED=1' in text and 'USER_CREATED=1' in text
    assert 'userdel --remove altcoin-deploy' in text
    assert 'groupdel altcoin-deploy' in text
    assert 'BOOTSTRAP_COMPLETE=1' in text
