from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/upgrade-vps-altcoin-research-installer.sh"


def test_installer_upgrade_is_pinned_to_the_known_13_to_15_file_transition():
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'EXPECTED_OLD_GIT_BLOB="f8f3508165d85adf2211c0b69d0fcf52e44c25db"' in text
    assert 'EXPECTED_NEW_GIT_BLOB="d319c87ee54d14c27e350008fa95e7f546191f9b"' in text
    assert 'EXPECTED_RECEIVER_GIT_BLOB="fe882cf49d1e10ea7d03cadff19d70dc685595b3"' in text
    assert "EXPECTED_SUDOERS=" in text
    assert '[[ "$CURRENT_GIT_BLOB" == "$EXPECTED_OLD_GIT_BLOB" ]]' in text


def test_installer_upgrade_replaces_only_the_fixed_installer_without_restarting_service():
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'INSTALLER="/usr/local/sbin/binance-altcoin-research-install"' in text
    assert 'RECEIVER="/usr/local/libexec/binance_altcoin_research_receiver.py"' in text
    assert 'mv -fT "$STAGED" "$INSTALLER"' in text
    assert 'mv -fT "$BACKUP" "$INSTALLER"' in text
    assert 'systemctl is-active --quiet "$SERVICE"' in text
    assert "systemctl restart" not in text
    assert "daemon-reload" not in text
    assert "sshd_config" not in text
    assert "/etc/systemd/system" not in text
    assert "Caddyfile" not in text
    assert "git fetch" not in text
    assert "shell=True" not in text


def test_installer_upgrade_script_passes_bash_syntax_check():
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True, capture_output=True, text=True)
