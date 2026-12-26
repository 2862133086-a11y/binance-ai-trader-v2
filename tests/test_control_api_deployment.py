"""静态验收独立控制 API 的 systemd、Caddy 和回滚边界。"""
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def test_systemd_unit_runs_only_isolated_loopback_control_api():
    unit = read("deploy/systemd/binance-control-api.service")
    assert "User=binance-control-api" in unit
    assert "Group=binance-control-api" in unit
    assert "EnvironmentFile=/etc/binance-ai-trader/control-api.env" in unit
    assert "ExecStart=/opt/binance-ai-trader-v2/.venv/bin/python -m backend.api.control_server" in unit
    assert "backend.api.server" not in unit
    assert "backend.trading.paper_runtime" not in unit
    assert "PAPER_RUNTIME_ENABLED" not in unit
    assert "PAPER_RUNTIME_EXECUTE" not in unit
    for directive in (
        "NoNewPrivileges=true",
        "PrivateTmp=true",
        "PrivateDevices=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "ProtectKernelTunables=true",
        "ProtectKernelModules=true",
        "ProtectControlGroups=true",
        "RestrictSUIDSGID=true",
        "CapabilityBoundingSet=",
    ):
        assert directive in unit


def test_caddy_template_preserves_loopback_host_and_hides_health_endpoint():
    caddy = read("deploy/caddy/control-api.Caddyfile.example")
    assert "reverse_proxy 127.0.0.1:8000" in caddy
    assert "header_up Host 127.0.0.1" in caddy
    assert '@health path /healthz' in caddy
    assert 'respond @health "Not Found" 404' in caddy
    assert "CONTROL_API_DOMAIN" in caddy


def test_preflight_uses_strict_control_plane_environment_allowlist():
    script = read("deploy/scripts/preflight-control-api.sh")
    assert 'Repository must be installed at /opt/binance-ai-trader-v2' in script
    assert 'UNIT_DST="/etc/systemd/system/binance-control-api.service"' in script
    assert '[[ -e "$UNIT_DST" || -L "$UNIT_DST" ]]' in script
    assert "systemctl show --property=LoadState --value" in script
    assert "refusing to overwrite or adopt it" in script
    assert 'runuser -u binance-control-api -- test -x' in script
    assert 'runuser -u binance-control-api -- test -r' in script
    assert 'import backend.api.control_server' in script
    assert "allowlist-only" in script
    assert '"PAPER_API_KEYS"' in script
    assert '"PAPER_ADMIN_OPERATOR_KEYS"' in script
    assert "PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS must be true" in script
    assert "Shared PAPER_ADMIN_KEYS is forbidden" in script
    assert "BINANCE_API_KEY" not in script
    assert "OPENAI_API_KEY" not in script


def test_deployment_scripts_are_valid_bash():
    scripts = sorted((ROOT / "deploy/scripts").glob("*control-api*.sh"))
    assert {p.name for p in scripts} == {
        "control-api-healthcheck.sh",
        "install-control-api.sh",
        "preflight-control-api.sh",
        "rollback-control-api.sh",
    }
    for script in scripts:
        subprocess.run(["bash", "-n", str(script)], check=True)


def test_rollback_only_disables_new_control_api_unit():
    rollback = read("deploy/scripts/rollback-control-api.sh")
    assert "binance-control-api.service" in rollback
    assert "binance-paper-api.service" not in rollback
    assert "binance-paper-runtime.service" not in rollback
    assert "systemctl restart caddy" not in rollback.lower()
    assert "systemctl stop caddy" not in rollback.lower()


def test_caddy_dashboard_template_serves_pwa_and_proxies_only_api():
    caddy = read("deploy/caddy/dashboard.Caddyfile.example")
    assert "CONTROL_API_DOMAIN" in caddy
    assert "    route {" in caddy
    assert "root * /opt/binance-ai-trader-v2/frontend/dist" in caddy
    assert "try_files {path} /index.html" in caddy
    assert "file_server" in caddy
    assert "@api path /api /api/*" in caddy
    assert "reverse_proxy @api 127.0.0.1:8000" in caddy
    assert "header_up Host 127.0.0.1" in caddy
    assert "Content-Security-Policy" in caddy
    assert "frame-ancestors 'none'" in caddy
    assert '@health path /healthz' in caddy
    assert 'respond @health "Not Found" 404' in caddy


def test_service_worker_never_caches_api_or_credentialed_requests():
    service_worker = read("frontend/public/sw.js")
    assert 'url.pathname === "/api"' in service_worker
    assert 'url.pathname.startsWith("/api/")' in service_worker
    assert 'url.pathname === "/healthz"' in service_worker
    assert 'request.headers.has("authorization")' in service_worker
    assert 'request.headers.has("cookie")' in service_worker
    assert 'request.method !== "GET"' in service_worker
    assert 'url.origin !== self.location.origin' in service_worker
