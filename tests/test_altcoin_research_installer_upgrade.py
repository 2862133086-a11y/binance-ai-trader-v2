"""Regression tests for the hash-pinned one-time installer upgrade."""
import ast
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/upgrade_altcoin_research_installer_once.py"


def test_upgrade_is_pinned_to_the_known_old_and_current_installer_blobs():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in {"OLD_GIT_BLOB", "NEW_GIT_BLOB", "TARGET"}:
                    values[target.id] = ast.literal_eval(node.value.args[0]) if target.id == "TARGET" else ast.literal_eval(node.value)
    assert values["OLD_GIT_BLOB"] == "f8f3508165d85adf2211c0b69d0fcf52e44c25db"
    assert values["NEW_GIT_BLOB"] == "d319c87ee54d14c27e350008fa95e7f546191f9b"
    assert values["TARGET"] == "/usr/local/sbin/binance-altcoin-research-install"


def test_upgrade_fails_closed_and_does_not_touch_deployment_policy():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "os.geteuid() != 0" in text
    assert "if current_hash != OLD_GIT_BLOB:" in text
    assert "if current_hash == NEW_GIT_BLOB:" in text
    assert "O_NOFOLLOW" in text
    assert "os.replace(temp_path, target)" in text
    assert "write_exclusive(backup, target_data, 0o600)" in text
    assert "atomic_install(backup_data, TARGET)" in text
    assert "chmod" in text
    for forbidden in ("sudoers", "sshd_config", "systemctl", "Caddyfile", "authorized_keys"):
        assert forbidden not in text


def test_candidate_installer_is_the_exact_main_source():
    import subprocess

    data = (ROOT / "deploy/binance_altcoin_research_installer.py").read_bytes()
    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    expected = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "NEW_GIT_BLOB" for target in node.targets)
    )
    assert blob == expected
    subprocess.run(["python", "-m", "py_compile", str(SCRIPT)], check=True)
