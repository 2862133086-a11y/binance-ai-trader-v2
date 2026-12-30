"""Security regression tests for the dedicated V3 signed deployment channel."""
import ast
import hashlib
import importlib.util
from pathlib import Path
import re
import subprocess
import json
import sys
import tarfile
from types import SimpleNamespace
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def assigned(path, name):
    tree = ast.parse(source(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == "set":
                return set(ast.literal_eval(node.value.args[0]))
            return ast.literal_eval(node.value)
    raise AssertionError(f"missing {name} in {path}")


def test_v3_installer_and_packager_have_identical_exact_allowlists():
    packaged = set(assigned("deploy/package_binance_v3_research_release.py", "FILES"))
    installed = assigned("deploy/binance_v3_research_installer.py", "EXPECTED")
    assert packaged == installed
    assert len(packaged) == 33
    assert "deploy/systemd/binance-v3-research.service" in packaged
    assert sum(path.startswith("backend/") and path.endswith(".py") for path in packaged) == 32


def test_v3_installer_is_root_only_and_pins_one_service_and_one_target():
    text = source("deploy/binance_v3_research_installer.py")
    assert 'SERVICE = "binance-v3-research.service"' in text
    assert 'TARGET = Path("/opt/binance-v3-research")' in text
    assert 'PUBLIC_KEY = Path("/etc/binance-v3-research-deploy/release-ed25519.pub")' in text
    assert 'SCHEMA = "binance-v3-research-release-v2"' in text
    assert "renameat2" in text
    assert "O_NOFOLLOW" in text
    assert "workflow_run_id" in text
    assert "manifest replay or rollback rejected" in text or "release replay or rollback rejected" in text
    assert '"/usr/bin/systemctl", "enable", "--now", SERVICE' in text
    assert '"service_reset_failed_before_activation"' in text
    reset_call = text.index('"service_reset_failed_before_activation"')
    activation_call = text.index('["/usr/bin/systemctl", "enable", "--now", SERVICE]')
    assert reset_call < activation_call
    assert "--public-snapshot-output /var/lib/binance-v3-publish-input/altcoin-research-v3.json" in text
    assert "UNIT_TARGET = Path(\"/etc/systemd/system/binance-v3-research.service\")" in text
    assert "DropInPaths" in text
    assert "V3 systemd unit fragment or drop-in layout is unexpected" in text
    assert "/usr/bin/setfacl" in text
    assert "u:{publisher.pw_name}:r-X" in text
    assert "UNIT_MEMBER = \"deploy/systemd/binance-v3-research.service\"" in text
    assert "def validate_unit_template(data):" in text
    assert "def atomic_install_unit(data):" in text
    assert "atomic_install_unit(files[UNIT_MEMBER])" in text
    assert "atomic_install_unit(original_unit)" in text
    assert "was_enabled = enabled_state.returncode == 0" in text
    assert '["/usr/bin/systemctl", "disable", SERVICE]' in text
    assert "ReadWritePaths=/var/lib/binance-v3-research /var/lib/binance-v3-publish-input" in text
    assert "/var/www/paperharbor" not in text
    assert "binance-altcoin-research.service" not in text
    assert "shell=True" not in text
    assert "DeploymentFailure messages are fixed, non-secret validation labels" in text
    assert "def run_checked(stage, command, **kwargs):" in text
    assert "V3 subprocess failed at {stage}" in text
    for stage in ("release_signature_verification", "staged_publisher_acl", "systemd_daemon_reload", "enable_and_start_research_service"):
        assert f'"{stage}"' in text
    assert "except subprocess.CalledProcessError:" in text


def test_v3_installer_preflights_staged_runtime_as_service_user_before_switch():
    text = source("deploy/binance_v3_research_installer.py")
    assert "def validate_staged_runtime(stage_backend, service_user, service_group):" in text
    assert "PYTHONPATH" in text
    assert '\"/usr/bin/systemd-run\"' in text
    assert '\"--property=RestrictSUIDSGID=true\"' in text
    assert '\"--property=CapabilityBoundingSet=\"' in text
    assert "preexec_fn=drop_privileges" not in text
    assert "os.setgroups([])" not in text
    assert "os.chmod(stage_backend, 0o750)" in text
    assert "os.chown(stage_import_root, 0, service_group.gr_gid)" in text
    assert "os.chmod(stage_import_root, 0o750)" in text
    assert "os.chmod(stage_import_root, 0o711)" not in text
    assert "os.chmod(parent, 0o750)" in text
    assert "--public-snapshot-output" in text
    call = "validate_staged_runtime(stage_backend, service_user, service_group)"
    assert call in text
    assert text.index("        " + call) < text.index("        if was_active:")


def test_v3_staged_preflight_diagnostics_are_bounded_and_non_sensitive():
    path = ROOT / "deploy/binance_v3_research_installer.py"
    spec = importlib.util.spec_from_file_location("v3_installer_diagnostics_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    missing = SimpleNamespace(
        stdout="",
        stderr="Traceback: ModuleNotFoundError: No module named 'private_internal_name'",
        returncode=1,
    )
    assert module._staged_preflight_failure_category(missing) == "module_not_found:private_internal_name"
    permission = SimpleNamespace(stdout="", stderr="PermissionError: /private/path", returncode=1)
    assert module._staged_preflight_failure_category(permission) == "permission_denied"
    cli = SimpleNamespace(stdout="", stderr="error: unrecognized arguments", returncode=2)
    assert module._staged_preflight_failure_category(cli) == "cli_argument_rejected"
    transient = SimpleNamespace(stdout="", stderr="Failed to start transient service unit", returncode=1)
    assert module._staged_preflight_failure_category(transient) == "systemd_transient_failed"
    unknown = SimpleNamespace(stdout="", stderr="sensitive arbitrary output", returncode=7)
    category = module._staged_preflight_failure_category(unknown)
    assert category == "runtime_exit_7"
    assert "sensitive" not in category
    help_missing = SimpleNamespace(stdout="usage: runtime", stderr="", returncode=0)
    assert module._staged_preflight_failure_category(help_missing) == "cli_option_missing"


def test_v3_installed_runtime_is_preflighted_after_exchange_under_systemd_sandbox():
    text = source("deploy/binance_v3_research_installer.py")
    assert "def validate_installed_runtime(service_user, service_group):" in text
    assert '"/usr/bin/systemd-run"' in text
    assert '"--property=WorkingDirectory={TARGET}"' in text
    assert '"--property=ProtectSystem=strict"' in text
    assert '"--property=ProtectHome=true"' in text
    assert '"--property=NoNewPrivileges=true"' in text
    assert '"--property=CapabilityBoundingSet="' in text
    assert "--public-snapshot-output" in text
    call = "validate_installed_runtime(service_user, service_group)"
    assert call in text
    assert text.index(call) < text.index('["/usr/bin/systemctl", "enable", "--now", SERVICE]')


def test_v3_installer_upgrade_pin_tracks_current_installer_source():
    text = source("scripts/upgrade-vps-binance-v3-research-installer.sh")
    match = re.search(r'EXPECTED_NEW_INSTALLER_GIT_BLOB="([0-9a-f]{40})"', text)
    assert match
    assert '"4d0e570f86a41ed4cea377330359c5c296db2323"' in text
    assert 'before-pr414-upgrade-20261230' in text
    data = (ROOT / "deploy/binance_v3_research_installer.py").read_bytes()
    actual = hashlib.sha1(b"blob " + str(len(data)).encode() + bytes([0]) + data).hexdigest()
    assert match.group(1) == actual


def test_v3_receiver_accepts_one_forced_command_and_one_fixed_installer():
    text = source("scripts/binance_v3_research_receiver.py")
    assert 'EXPECTED_COMMAND = "deploy-binance-v3-research"' in text
    assert 'os.environ.get("SSH_ORIGINAL_COMMAND", "") != EXPECTED_COMMAND' in text
    assert "sudo" not in text
    assert "request.json" in text
    assert "binance-v3-deploy/status" in text
    assert "shell=True" not in text
    assert "OUTER_MAX = 3 * 1024 * 1024" in text
    assert "fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)" in text
    assert 'stale or active deployment bundle already exists' in text
    assert 'created_files.add(destination)' in text
    assert 'for path in created_files:' in text
    assert 'os.replace(marker_temp, REQUEST)' in text
    assert 'os.fsync(directory_fd)' in text


def test_v3_bootstrap_is_pinned_and_does_not_change_shared_ssh_or_system_configuration():
    text = source("scripts/bootstrap-vps-binance-v3-research-deploy.sh")
    assert 'EXPECTED_RECEIVER_GIT_BLOB="' in text
    assert 'EXPECTED_INSTALLER_GIT_BLOB="' in text
    assert 'EXPECTED_UNIT_GIT_BLOB="' in text
    assert "sshd_config" not in text or "尚未修改V2.2、PaperHarbor、Caddy、sshd_config" in text
    assert "/etc/sudoers" not in text
    assert "sudoers" not in text.lower()
    assert "systemctl enable --now binance-v3-research-install.path" in text
    assert "systemctl enable --now binance-v3-research.service" not in text
    assert "systemctl start binance-v3-research.service" not in text
    assert "binance_v3_research_install_worker.py" in text
    assert "chown root:root /var/lib/binance-v3-deploy" in text
    assert "chmod 0711 /var/lib/binance-v3-deploy" in text
    assert "/var/lib/binance-v3-deploy/incoming/.receiver.lock" in text
    assert "COINGECKO_DEMO_API_KEY" in text
    assert "BINANCE_V3_RESEARCH_BOOTSTRAP_OK" in text


def test_v3_deploy_workflow_is_manual_protected_and_uses_pinned_ssh():
    text = source(".github/workflows/vps-binance-v3-research-deploy.yml")
    assert "workflow_dispatch:" in text
    assert "environment: vps-v3-research-deploy" in text
    assert "github.ref == 'refs/heads/main'" in text
    assert "StrictHostKeyChecking=yes" in text
    assert "BINANCE_V3_SIGNING_PRIVATE_KEY_B64" in text
    assert "BINANCE_V3_DEPLOY_SSH_PRIVATE_KEY" in text
    assert "deploy-binance-v3-research" in text
    assert "workflow_run_id" not in text  # generated by GitHub context, not user input


def test_v3_bootstrap_shell_syntax_and_pinned_git_blob_ids_are_exact():
    script = ROOT / "scripts/bootstrap-vps-binance-v3-research-deploy.sh"
    subprocess.run(["bash", "-n", str(script)], check=True)
    text = script.read_text(encoding="utf-8")
    pins = {
        "EXPECTED_RECEIVER_GIT_BLOB": "scripts/binance_v3_research_receiver.py",
        "EXPECTED_WORKER_GIT_BLOB": "scripts/binance_v3_research_install_worker.py",
        "EXPECTED_INSTALLER_GIT_BLOB": "deploy/binance_v3_research_installer.py",
        "EXPECTED_UNIT_GIT_BLOB": "deploy/systemd/binance-v3-research.service",
        "EXPECTED_WORKER_UNIT_GIT_BLOB": "deploy/systemd/binance-v3-research-install-worker.service",
        "EXPECTED_PATH_UNIT_GIT_BLOB": "deploy/systemd/binance-v3-research-install.path",
    }
    for variable, relative in pins.items():
        match = re.search(rf'{variable}="([0-9a-f]{{40}})"', text)
        assert match, f"missing pinned blob for {variable}"
        data = (ROOT / relative).read_bytes()
        actual = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        assert match.group(1) == actual


def test_v3_release_packager_builds_a_verifiable_ed25519_bundle():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        private_key = root / "private.pem"
        public_key = root / "public.pem"
        output = root / "release"
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "Ed25519", "-out", str(private_key)],
            check=True,
        )
        subprocess.run(
            ["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
            check=True,
        )
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "deploy/package_binance_v3_research_release.py"),
                "--commit",
                "a" * 40,
                "--run-id",
                "123",
                "--signing-key",
                str(private_key),
                "--output",
                str(output),
            ],
            check=True,
        )
        subprocess.run(
            [
                "openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(public_key),
                "-rawin", "-in", str(output / "manifest.json"),
                "-sigfile", str(output / "manifest.sig"),
            ],
            check=True,
        )
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["schema"] == "binance-v3-research-release-v2"
        assert manifest["commit"] == "a" * 40
        assert manifest["workflow_run_id"] == 123
        assert manifest["file_count"] == 33
        with tarfile.open(output / "research.tar.gz", "r:gz") as archive:
            assert set(archive.getnames()) == set(assigned(
                "deploy/package_binance_v3_research_release.py", "FILES"
            ))


def test_v3_systemd_worker_is_fixed_root_only_and_uses_no_sudo():
    worker = source("scripts/binance_v3_research_install_worker.py")
    assert 'INSTALLER = "/usr/local/sbin/binance-v3-research-install"' in worker
    assert 'os.geteuid() != 0' in worker
    assert 'subprocess.run(\n            [INSTALLER]' in worker
    assert "shell=True" not in worker
    assert "sudo" not in worker
    assert "request.json" in worker
    assert "status directory metadata rejected" in worker
    assert "V3_INSTALLER_DIAGNOSTIC" in worker
    assert "installer_rejected: " in worker
    assert 'for name in ("manifest.json", "manifest.sig", "research.tar.gz")' in worker
    assert "os.fsync(directory_fd)" in worker


def test_v3_systemd_path_triggers_only_the_fixed_install_worker():
    path_unit = source("deploy/systemd/binance-v3-research-install.path")
    service_unit = source("deploy/systemd/binance-v3-research-install-worker.service")
    assert "PathExists=/var/lib/binance-v3-deploy/incoming/request.json" in path_unit
    assert "Unit=binance-v3-research-install-worker.service" in path_unit
    assert "User=root" in service_unit
    assert "ExecStart=/usr/bin/python3 /usr/local/libexec/binance_v3_research_install_worker.py" in service_unit
    assert "TimeoutStartSec=26min" in service_unit

def test_v3_deploy_receiver_uses_atomic_request_marker_after_durable_bundle_write():
    text = source("scripts/binance_v3_research_receiver.py")
    marker_write = text.index('marker.write((request_id + "\\n").encode("ascii"))')
    marker_replace = text.index("os.replace(marker_temp, REQUEST)")
    request_directory_sync = text.index("os.fsync(directory_fd)", marker_replace)
    assert marker_write < marker_replace < request_directory_sync
    assert "fcntl.LOCK_EX | fcntl.LOCK_NB" in text


def test_v3_existing_host_bootstrap_preserves_research_state_and_pins_sources():
    script = ROOT / "scripts/bootstrap-vps-binance-v3-research-deploy-existing.sh"
    subprocess.run(["bash", "-n", str(script)], check=True)
    text = script.read_text(encoding="utf-8")
    pins = {
        "e6d689ddef62bc283074e5e018c1c56d0a038fbb": "scripts/binance_v3_research_receiver.py",
        "0facda0d5fa56d55d2e291fb4c885848c1aa9f4b": "scripts/binance_v3_research_install_worker.py",
        "f8d7d320b254021728adc9cee8d273ce34271001": "deploy/binance_v3_research_installer.py",
        "89e49c51bfb2014e8c66a29618dcd1618f373116": "deploy/systemd/binance-v3-research.service",
        "36d9293483acc86fa6c3906c3d715f5ff8086b38": "deploy/systemd/binance-v3-research-install-worker.service",
        "9ea482be0958a314501b02e139a5eb82c5361b96": "deploy/systemd/binance-v3-research-install.path",
    }
    match = re.search(r"EXPECTED=\(.*?\)\n", text, re.S)
    assert match
    for digest, relative in pins.items():
        data = (ROOT / relative).read_bytes()
        actual = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        assert digest == actual
        assert digest in match.group(0)
    assert "id binance-v3-research" in text
    assert "/opt/binance-v3-research/venv/bin/python" in text
    assert "systemctl enable --now binance-v3-research-install.path" in text
    assert "systemctl enable --now binance-v3-research.service" not in text
    assert "systemctl start binance-v3-research.service" not in text
    assert "systemctl disable binance-v3-research.service" not in text
    assert "sshd_config" not in text
    assert "sudoers" not in text


def test_v3_installer_upgrade_is_pinned_atomic_and_preserves_old_binary():
    script = ROOT / "scripts/upgrade-vps-binance-v3-research-installer.sh"
    subprocess.run(["bash", "-n", str(script)], check=True)
    text = script.read_text(encoding="utf-8")
    installer = (ROOT / "deploy/binance_v3_research_installer.py").read_bytes()
    actual = hashlib.sha1(b"blob " + str(len(installer)).encode() + b"\0" + installer).hexdigest()
    match = re.search(r'^EXPECTED_NEW_INSTALLER_GIT_BLOB="([0-9a-f]{40})"$', text, re.M)
    assert match and match.group(1) == actual
    assert "65883e4f001f641998b07657f87bbcbedbd5f42b" in text
    assert "befffcc0b91f95c6bd1b909fc7434cd6d168da48" in text
    assert "605afbe34c7ae5aaf1f2feaa7df677c14a36b54e" in text
    assert "34f7b93ce3f95be2a5976b4a33b3598367d4c27f" in text
    assert "31a48ff646be1533abfbecdd20e2f98f8481f744" in text
    assert "b41ec7665072e6dee24fc3223c6d1e98a75c48f4" in text
    assert "61a7752cd391096d57b1f02018fcb0796d1aea49" in text
    assert "1d40797759704ac8ae6b1e2681ff319ec1ee0430" in text  # Previous VPS installer blob.
    assert "f6610e281d72746bb962f2c6d02808bc37762dec" in text  # Current VPS installer blob; fail closed for other versions.
    assert "af713f66b738fa4487e22b0cbec08a491e9835e5" in text  # PR #404 VPS installer blob.
    assert 'BACKUP="${TARGET}.before-pr410-upgrade-20261230"' in text
    assert 'cp -a -- "$TARGET" "$BACKUP"' in text
    assert "os.replace(source,target)" in text
    assert "systemctl" not in text
    assert "BINANCE_V3_INSTALLER_UPGRADE_OK" in text
