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
    assert len(packaged) == 13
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
                        assert len(node.args[0].elts) in {3, 4}
                        assert isinstance(node.args[0].elts[1], ast.Constant)
                        assert node.args[0].elts[1].value in {"stop", "restart", "is-active"}
                        assert isinstance(node.args[0].elts[-1], ast.Name)
                        assert node.args[0].elts[-1].id == "SERVICE"
    assert "renameat2" in text
    assert "os.chmod(stage_backend, 0o750)" in text
    assert "len(signature) != 64" in text
    assert "daemon-reload" not in text
    assert "/etc/systemd/system" not in text
    assert "Caddyfile" not in text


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
