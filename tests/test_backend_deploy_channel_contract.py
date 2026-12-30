from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_backend_receiver_has_only_upload_and_status_commands():
    source = (ROOT / "scripts/binance_backend_receiver.py").read_text(encoding="utf-8")
    assert 'command == "deploy-backend"' in source
    assert 'command == "status"' in source
    assert "subprocess" not in source
    assert 'EXPECTED_ACCOUNT = "binance-backend-deploy"' in source
    assert "BACKEND_BUNDLE_RECEIVED" in source


def test_backend_bootstrap_isolated_and_does_not_touch_existing_deploy_or_caddy():
    path = ROOT / "scripts/bootstrap-vps-paper-api-backend-deploy.sh"
    source = path.read_text(encoding="utf-8")
    assert "binance-backend-deploy" in source
    assert "authorized_keys" in source
    assert "systemctl enable --now binance-backend-deploy.path" in source
    assert "sudoers" not in source.lower()
    assert "sshd_config" not in source
    assert "Caddyfile" not in source
    assert "vps-deploy" not in source
    assert "systemctl restart binance-paper-api.service" not in source
    subprocess.run(["bash", "-n", str(path)], check=True)


def test_backend_path_unit_triggers_only_the_fixed_root_service():
    path_unit = (ROOT / "deploy/systemd/binance-backend-deploy.path").read_text(encoding="utf-8")
    service = (ROOT / "deploy/systemd/binance-backend-deploy.service").read_text(encoding="utf-8")
    assert "PathExists=/var/lib/binance-backend-deploy/incoming/bundle.tar" in path_unit
    assert "Unit=binance-backend-deploy.service" in path_unit
    assert "User=root" in service
    assert "ExecStart=/usr/local/sbin/binance-backend-deploy" in service
    assert "TimeoutStartSec=240" in service


def test_backend_activation_requires_database_backup_and_auth_health_contract():
    source = (ROOT / "deploy/binance_backend_deploy_runner.py").read_text(encoding="utf-8")
    assert "source_db.backup(destination_db)" in source
    assert "PRAGMA quick_check" in source
    assert "/api/v1/auth/session" in source
    assert "/api/v1/paper/account" in source
    assert "activate_release(" in source
    assert "restart_and_check=_restart_and_check" in source
    assert "binance-paper-api.service" in source
    assert "ExecStart=" in source


def test_password_utility_is_standalone_and_never_restarts_services():
    source = (ROOT / "deploy/set_paper_api_password.py").read_text(encoding="utf-8")
    assert "getpass.getpass" in source
    assert "hashlib.scrypt" in source
    assert "AUTH_PASSWORD_HASH" in source
    assert "os.replace" in source
    assert "systemctl" not in source
    assert "print(password" not in source


def test_caddy_route_script_is_narrow_reversible_and_syntax_valid():
    path = ROOT / "scripts/enable-paper-api-caddy-route.sh"
    source = path.read_text(encoding="utf-8")
    assert "@paperApi path /api/v1/*" in source
    assert "reverse_proxy 127.0.0.1:8000" in source
    assert '@blocked path /api /api/* /healthz' in source
    assert "caddy validate" in source
    assert "systemctl reload caddy" in source
    assert "before-paper-api-auth" in source
    assert "systemctl restart" not in source
    subprocess.run(["bash", "-n", str(path)], check=True)
