from pathlib import Path
import subprocess


def test_vps_admin_dispatcher_upgrade_script_has_valid_bash_syntax():
    script = Path("scripts/upgrade-vps-admin-dispatcher.sh")
    result = subprocess.run(
        ["bash", "-n", str(script)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_vps_admin_dispatcher_upgrade_is_pinned_and_scoped():
    content = Path("scripts/upgrade-vps-admin-dispatcher.sh").read_text(encoding="utf-8")
    assert 'SOURCE_EXPECTED_SHA256="e2473f4247a731880df919af1a3f856519284360571318c7707c98e848b62b2c"' in content
    assert 'TARGET="/usr/local/libexec/vps_admin_dispatcher.py"' in content
    assert 'BACKUP_ROOT="/var/backups"' in content
    assert '[[ -f "$TARGET" && ! -L "$TARGET" ]]' in content
    assert '[[ "$(stat -c \'%u:%g:%a\' "$TARGET")" == "0:0:755" ]]' in content
    assert 'mv -fT -- "$tmp_target" "$TARGET"' in content
    assert 'DISPATCHER_UPGRADE_FAILED_RESTORED' in content
    assert 'DISPATCHER_UPGRADE_SUCCESS' in content
    assert "authorized_keys" not in content
    assert "systemctl" not in content
