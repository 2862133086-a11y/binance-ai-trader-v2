"""静态验收独立控制 API 的 systemd、Caddy 和回滚边界。"""
from pathlib import Path
import errno
import os
import pty
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def test_systemd_unit_runs_only_isolated_loopback_control_api():
    unit = read("deploy/systemd/binance-control-api.service")
    assert "User=binance-control-api" in unit
    assert "Group=binance-control-api" in unit
    assert "EnvironmentFile=/etc/binance-ai-trader-control-api/control-api.env" in unit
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
    assert 'ENV_FILE="/etc/binance-ai-trader-control-api/control-api.env"' in script
    assert "CONTROL_API_ENV_FILE" not in script
    assert '[[ ! -L "$ENV_DIR" && -d "$ENV_DIR" ]]' in script
    assert '[[ ! -L "$ENV_FILE" && -f "$ENV_FILE" ]]' in script
    assert 'root:binance-control-api mode 0750' in script
    assert '[[ -e "$UNIT_DST" || -L "$UNIT_DST" ]]' in script
    assert "systemctl show --property=LoadState --value" in script
    assert "refusing to overwrite or adopt it" in script
    assert 'runuser -u binance-control-api -- test -x' in script
    assert 'runuser -u binance-control-api -- test -r' in script
    assert 'id -Gn binance-control-api)" == "binance-control-api"' in script
    assert 'runuser -u binance-control-api -- test -r "$ENV_FILE"' in script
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
        "generate-control-api-keys.sh",
        "install-control-api.sh",
        "preflight-control-api.sh",
        "reveal-control-api-keys-once.sh",
        "rollback-control-api.sh",
        "setup-control-api-account.sh",
        "stage-control-api-release.sh",
    }
    for script in scripts:
        subprocess.run(["bash", "-n", str(script)], check=True)


def test_release_staging_is_exact_commit_atomic_and_does_not_touch_live_services():
    script = read("deploy/scripts/stage-control-api-release.sh")
    assert 'readonly EXPECTED_BRANCH="feat/isolated-control-api"' in script
    assert 'readonly TARGET="/opt/binance-ai-trader-v2"' in script
    assert 'RELEASE_SHA="$1"' in script
    assert 'archive --format=tar "$RELEASE_SHA"' in script
    assert 'merge-base --is-ancestor "$RELEASE_SHA" FETCH_HEAD' in script
    assert 'find "$STAGE_DIR" -type l -print -quit' in script
    assert "source archive contains symlinks" in script
    assert 'mktemp -d /opt/.binance-ai-trader-v2.stage.' in script
    assert 'mv -T -- "$STAGE_DIR" "$TARGET"' in script
    assert 'python3 -m venv "$STAGE_DIR/.venv"' in script
    assert 'runuser -u "$SOURCE_OWNER" -- env HOME="$SOURCE_HOME"' in script
    assert 'BUILD_USER="nobody"' in script
    assert 'runuser -u "$BUILD_USER" -- env HOME="$BUILD_HOME"' in script
    assert 'runuser -u "$SOURCE_OWNER" -- env HOME="$SOURCE_HOME" "$STAGE_DIR/.venv/bin/python"' not in script
    assert 'runuser -u "$SOURCE_OWNER" -- env HOME="$SOURCE_HOME" bash -c' not in script
    assert 'SOURCE_HOME="$(getent passwd "$SOURCE_OWNER" | cut -d: -f6)"' in script
    assert 'npm ci --no-audit --no-fund' in script
    assert 'rm -rf -- "$STAGE_DIR/frontend/node_modules" "$BUILD_HOME"' in script
    assert 'build output contains symlinks outside the virtualenv' in script
    assert 'post-move virtualenv verification failed' in script
    assert "RELEASE_PUBLISHED=1" in script
    assert "RELEASE_PUBLISHED=0" in script
    assert 'rm -rf -- "$TARGET"' in script
    assert '$(cat "$TARGET/RELEASE_COMMIT")' in script
    assert 'updated = data.replace(old_prefix, new_prefix)' in script
    assert 'entry.write_bytes(updated)' in script
    assert 'npm ci --no-audit --no-fund' in script
    assert 'npm run build' in script
    assert 'chown -R root:root "$STAGE_DIR"' in script
    assert 'ProtectHome' not in script
    assert 'systemctl ' not in script
    assert 'control-api.env' not in script
    assert "caddy reload" not in script.lower()
    assert "caddy stop" not in script.lower()
    assert "caddy start" not in script.lower()
    assert "/etc/caddy/" not in script.lower()
    assert 'PAPER_RUNTIME_ENABLED' not in script
    assert 'rm -rf -- "$STAGE_DIR"' in script
    assert 'git clean' not in script
    assert 'git reset --hard' not in script


def test_rollback_only_disables_new_control_api_unit():
    rollback = read("deploy/scripts/rollback-control-api.sh")
    assert "binance-control-api.service" in rollback
    assert "binance-paper-api.service" not in rollback
    assert "binance-paper-runtime.service" not in rollback
    assert "systemctl restart caddy" not in rollback.lower()
    assert "systemctl stop caddy" not in rollback.lower()
    assert 'systemctl stop "$UNIT"' in rollback
    assert 'systemctl show --property=ActiveState --value "$UNIT"' in rollback
    assert '"$ACTIVE_STATE" != "inactive" && "$ACTIVE_STATE" != "failed"' in rollback
    assert 'systemctl stop "$UNIT" || true' not in rollback
    assert "credentials, and Caddy configuration were left untouched" in rollback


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


def test_frontend_api_requests_reject_redirects_and_remain_same_origin():
    app = read("frontend/src/App.jsx")
    assert "apiUrl.origin !== window.location.origin" in app
    assert 'redirect: "error"' in app
    assert 'cache: "no-store"' in app
    assert "首次使用需由服务器管理员创建" in app
    assert "先用只读密钥登录" in app
    assert "登录后如需人工风险控制" in app
    assert '<Panel title="控制台登录"' in app
    assert 'placeholder="粘贴只读 API 密钥"' in app
    assert '{busy ? "验证中…" : "登录"}' in app
    assert "setOperatorId" not in app
    assert "X-Operator-ID" not in app
    assert "操作员标识" not in app
    assert "const optional = (promise)" in app
    assert "if (runtimeResult.error) throw runtimeResult.error" in app
    assert 'runtime?.status === "disconnected"' in app
    assert "模拟交易运行时按安全要求保持关闭" in app


def test_service_worker_never_caches_api_or_credentialed_requests():
    service_worker = read("frontend/public/sw.js")
    assert 'url.pathname === "/api"' in service_worker
    assert 'url.pathname.startsWith("/api/")' in service_worker
    assert 'url.pathname === "/healthz"' in service_worker
    assert 'request.headers.has("authorization")' in service_worker
    assert 'request.headers.has("cookie")' in service_worker
    assert 'request.method !== "GET"' in service_worker
    assert 'url.origin !== self.location.origin' in service_worker


def test_credential_generator_is_atomic_private_and_never_prints_secrets():
    script = read("deploy/scripts/generate-control-api-keys.sh")
    assert 'ENV_FILE="/etc/binance-ai-trader-control-api/control-api.env"' in script
    assert 'Existing credential directory must already be root:$SERVICE_GROUP mode 0750' in script
    assert 'refusing to change its permissions' in script
    assert 'Existing credential directory is not empty; refusing to adopt it.' in script
    assert 'find "$ENV_DIR" -mindepth 1 -maxdepth 1 -print -quit' in script
    assert "secrets.token_hex(32)" in script
    assert "tempfile.mkstemp" in script
    assert "os.link(temporary_path, path, follow_symlinks=False)" in script
    assert "os.fchmod(fd, 0o640)" in script
    assert 'install -d -o root -g "$SERVICE_GROUP" -m 0750' in script
    assert "id binance-control-api" in script
    assert 'id -Gn binance-control-api)" != "$SERVICE_GROUP"' in script
    assert '[[ -L "$ENV_DIR" ]]' in script
    assert 'stat -c \'%U:%G:%a\' "$ENV_DIR"' in script
    assert "Refusing to overwrite existing credentials" in script
    assert "PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS=true" in script
    assert "PAPER_ADMIN_OPERATOR_KEYS='" in script
    assert "Secret values were not printed" in script
    assert "print(read_key)" not in script
    assert "print(admin_key)" not in script
    assert "systemctl start" not in script
    assert "binance-paper" not in script



def test_one_time_credential_reveal_is_interactive_root_only_and_single_use():
    script = read("deploy/scripts/reveal-control-api-keys-once.sh")
    assert 'if [[ "$EUID" -ne 0 ]]' in script
    assert 'sys.stdin.isatty()' in script
    assert 'sys.stdout.isatty()' in script
    assert 'os.O_EXCL' in script
    assert 'os.O_NOFOLLOW' in script
    assert 'os.open(env_dir, directory_flags)' in script
    assert 'os.open("control-api.env", file_flags, dir_fd=directory_fd)' in script
    assert 'os.fstat(credential_fd)' in script
    assert 'os.stat(marker, dir_fd=directory_fd, follow_symlinks=False)' in script
    assert 'os.open(marker, flags, 0o600, dir_fd=directory_fd)' in script
    assert 'os.fchmod(fd, 0o600)' in script
    assert 'control-api.keys-shown' in script
    assert 'DISPLAY ONCE' in script
    assert 'PAPER_API_KEYS' in script
    assert 'PAPER_ADMIN_OPERATOR_KEYS' in script
    assert 're.fullmatch(r"[0-9a-f]{64}"' in script
    assert 'print(read_keys[0])' in script
    assert 'print(admin_key)' in script
    assert 'sys.stdout.isatty()' in script
    assert 'tee ' not in script
    assert 'systemctl' not in script


def test_control_api_account_setup_is_noninteractive_and_refuses_identity_drift():
    script = read("deploy/scripts/setup-control-api-account.sh")
    assert 'GROUP="binance-control-api"' in script
    assert 'USER="binance-control-api"' in script
    assert 'groupadd --system "$GROUP"' in script
    assert 'useradd --system --gid "$GROUP"' in script
    assert '--home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin' in script
    assert "refusing to modify it" in script
    assert "No application files, credentials, systemd units, or running services were changed." in script
    assert "systemctl" not in script
    assert "PAPER_API_KEYS" not in script
    assert 'id -Gn "$USER")" == "$GROUP"' in script



def _embedded_python(script, pattern):
    match = re.search(pattern, script, re.DOTALL)
    assert match, "embedded Python block not found"
    return match.group(1)


def _run_tty_python(code, response):
    pid, master_fd = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-c", code])
    output = bytearray()
    prompt = b"Type DISPLAY ONCE to continue: "
    try:
        # Linux PTY masters report EIO when the child exits and closes the
        # slave before the expected prompt is observed. Treat it as EOF so
        # the caller can assert the child's actual status and captured output.
        while prompt not in output:
            try:
                chunk = os.read(master_fd, 4096)
            except OSError as error:
                if error.errno == errno.EIO:
                    break
                raise
            if not chunk:
                break
            output.extend(chunk)
        if prompt in output:
            os.write(master_fd, response.encode() + b"\\n")
        while True:
            try:
                chunk = os.read(master_fd, 4096)
            except OSError as error:
                if error.errno == errno.EIO:
                    break
                raise
            if not chunk:
                break
            output.extend(chunk)
    finally:
        os.close(master_fd)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), output.decode(errors="replace")


def test_credential_generator_embedded_python_runs_in_isolated_subprocess(tmp_path):
    script = read("deploy/scripts/generate-control-api-keys.sh")
    code = _embedded_python(
        script,
        r'python3 - "\$ENV_FILE" "\$SERVICE_GROUP" <<\'PY\'\n(.*?)\nPY',
    )
    code = code.replace(
        "gid = grp.getgrnam(group_name).gr_gid",
        "gid = os.getgid()",
    ).replace(
        "os.fchown(fd, 0, gid)",
        "os.fchown(fd, os.getuid(), gid)",
    )
    env_file = tmp_path / "control-api.env"
    command = [sys.executable, "-c", code, str(env_file), "isolated-test-group"]

    first = subprocess.run(command, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stderr
    assert first.stdout == ""
    assert "token_hex" not in first.stderr
    assert env_file.stat().st_mode & 0o777 == 0o640

    contents = env_file.read_text()
    read_match = re.search(r"^PAPER_API_KEYS=([0-9a-f]{64})$", contents, re.MULTILINE)
    admin_match = re.search(
        r'^PAPER_ADMIN_OPERATOR_KEYS=\'\{"risk-admin":"([0-9a-f]{64})"\}\'$',
        contents,
        re.MULTILINE,
    )
    assert read_match and admin_match
    assert read_match.group(1) != admin_match.group(1)
    original = env_file.read_bytes()

    second = subprocess.run(command, capture_output=True, text=True, check=False)
    assert second.returncode != 0
    assert env_file.read_bytes() == original


def test_one_time_credential_reveal_subprocess_requires_tty_confirmation_and_consumes_marker(tmp_path):
    script = read("deploy/scripts/reveal-control-api-keys-once.sh")
    code = _embedded_python(
        script,
        r"python3 - <<'PY'\n(.*?)\nPY",
    )
    env_dir = tmp_path
    env_file = env_dir / "control-api.env"
    read_key = "1" * 64
    admin_key = "2" * 64
    env_file.write_text(
        f"PAPER_API_KEYS={read_key}\n"
        f"PAPER_ADMIN_OPERATOR_KEYS='{{\"risk-admin\":\"{admin_key}\"}}'\n"
    )
    env_file.chmod(0o640)
    env_dir.chmod(0o750)

    code = code.replace(
        'env_file = "/etc/binance-ai-trader-control-api/control-api.env"',
        f"env_file = {str(env_file)!r}",
    ).replace(
        'env_dir = "/etc/binance-ai-trader-control-api"',
        f"env_dir = {str(env_dir)!r}",
    ).replace(
        'gid = grp.getgrnam("binance-control-api").gr_gid',
        "gid = os.getgid()",
    ).replace(
        "(directory_stat.st_uid, directory_stat.st_gid, stat.S_IMODE(directory_stat.st_mode)) != (0, gid, 0o750)",
        "(directory_stat.st_uid, directory_stat.st_gid, stat.S_IMODE(directory_stat.st_mode)) != (os.getuid(), gid, 0o750)",
    ).replace(
        "(file_stat.st_uid, file_stat.st_gid, stat.S_IMODE(file_stat.st_mode)) != (0, gid, 0o640)",
        "(file_stat.st_uid, file_stat.st_gid, stat.S_IMODE(file_stat.st_mode)) != (os.getuid(), gid, 0o640)",
    ).replace(
        "os.fchown(fd, 0, 0)",
        "os.fchown(fd, os.getuid(), os.getgid())",
    )

    non_tty = subprocess.run(
        [sys.executable, "-c", code],
        input="DISPLAY ONCE\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert non_tty.returncode != 0
    assert "Refusing non-interactive output" in non_tty.stderr
    assert read_key not in non_tty.stdout + non_tty.stderr
    assert not list(env_dir.glob("control-api.keys-shown.*"))

    wrong_status, wrong_output = _run_tty_python(code, "NO")
    assert wrong_status != 0
    assert "Cancelled" in wrong_output
    assert read_key not in wrong_output and admin_key not in wrong_output
    assert not list(env_dir.glob("control-api.keys-shown.*"))

    success_status, success_output = _run_tty_python(code, "DISPLAY ONCE")
    assert success_status == 0
    assert read_key in success_output and admin_key in success_output
    markers = list(env_dir.glob("control-api.keys-shown.*"))
    assert len(markers) == 1
    assert markers[0].stat().st_mode & 0o777 == 0o600

    repeat_status, repeat_output = _run_tty_python(code, "DISPLAY ONCE")
    assert repeat_status != 0
    assert "already been displayed once" in repeat_output
    assert read_key not in repeat_output and admin_key not in repeat_output



def _run_installer_with_systemctl_stubs(tmp_path, *, restart_fail=False, health_fail=False,
                                       stop_fail=False, active_state="inactive",
                                       disable_fail=False, mutate_unit=False,
                                       existing_unit=False):
    """Execute the real installer against a temporary filesystem and fake systemctl."""
    repo = tmp_path / "repo"
    scripts = repo / "deploy" / "scripts"
    systemd = repo / "deploy" / "systemd"
    scripts.mkdir(parents=True)
    systemd.mkdir(parents=True)
    source = systemd / "binance-control-api.service"
    source.write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")

    installer = read("deploy/scripts/install-control-api.sh")
    destination = tmp_path / "systemd" / "binance-control-api.service"
    installer = installer.replace(
        'UNIT_DST="/etc/systemd/system/binance-control-api.service"',
        f'UNIT_DST="{destination}"',
    )
    installer = installer.replace(
        'mktemp /etc/systemd/system/.binance-control-api.service.XXXXXXXX',
        f'mktemp "{tmp_path / "systemd"}/.binance-control-api.service.XXXXXXXX"',
    )
    # CI is unprivileged; bypass only the root precondition in this isolated harness.
    installer = installer.replace(
        'if [[ "$EUID" -ne 0 ]]; then', 'if false; then', 1,
    )
    (scripts / "install-control-api.sh").write_text(installer, encoding="utf-8")
    (scripts / "preflight-control-api.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    health = scripts / "control-api-healthcheck.sh"
    health.write_text("#!/usr/bin/env bash\n" + ("exit 1\n" if health_fail else "exit 0\n"))
    for path in scripts.iterdir():
        path.chmod(0o755)

    destination.parent.mkdir()
    if existing_unit:
        destination.write_text("pre-existing unit\n", encoding="utf-8")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "systemctl.log"
    stub = bindir / "systemctl"
    stub.write_text(
        """#!/usr/bin/env bash
set -eu
if [[ "$1" == stop && -n "\${UNIT_DST_FOR_TEST:-}" ]]; then
  printf 'foreign replacement\\n' > "$UNIT_DST_FOR_TEST"
fi
printf '%s\\n' "$*" >> "$SYSTEMCTL_LOG"
case "$1" in
  restart) [[ "\${RESTART_FAIL:-0}" != 1 ]] ;;
  stop) [[ "\${STOP_FAIL:-0}" != 1 ]] ;;
  show) printf '%s\\n' "\${ACTIVE_STATE:-inactive}" ;;
  disable) [[ "\${DISABLE_FAIL:-0}" != 1 ]] ;;
  *) exit 0 ;;
esac
""",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    install_stub = bindir / "install"
    install_stub.write_text(
        "#!/usr/bin/env bash\\nset -eu\\n"
        "while [[ \\$# -gt 2 ]]; do shift; done\\n"
        "source=\\$((0))\\n"
        "cp -- \\$1 \\$2\\n"
        "chmod 0644 \\$2\\n",
        encoding="utf-8",
    )
    install_stub.chmod(0o755)
    env = os.environ.copy()
    env.update({
        "PATH": f"{bindir}:{env['PATH']}",
        "SYSTEMCTL_LOG": str(log),
        "RESTART_FAIL": "1" if restart_fail else "0",
        "STOP_FAIL": "1" if stop_fail else "0",
        "ACTIVE_STATE": active_state,
        "DISABLE_FAIL": "1" if disable_fail else "0",
    })
    if mutate_unit:
        env["UNIT_DST_FOR_TEST"] = str(destination)

    result = subprocess.run(
        ["bash", str(scripts / "install-control-api.sh")],
        capture_output=True, text=True, env=env, check=False,
    )
    return result, destination, log


def test_control_api_installer_refuses_existing_unit_without_overwrite(tmp_path):
    result, destination, log = _run_installer_with_systemctl_stubs(tmp_path, existing_unit=True)
    assert result.returncode != 0
    assert destination.read_text() == "pre-existing unit\n"
    assert not log.exists()


def test_control_api_installer_restart_failure_rolls_back_stopped_disabled_unit(tmp_path):
    result, destination, log = _run_installer_with_systemctl_stubs(tmp_path, restart_fail=True)
    assert result.returncode != 0
    assert not destination.exists()
    commands = log.read_text().splitlines()
    assert "stop binance-control-api.service" in commands
    assert "disable binance-control-api.service" in commands


def test_control_api_installer_healthcheck_failure_rolls_back(tmp_path):
    result, destination, log = _run_installer_with_systemctl_stubs(tmp_path, health_fail=True)
    assert result.returncode != 0
    assert not destination.exists()
    assert "stop binance-control-api.service" in log.read_text()


def test_control_api_installer_retains_unit_when_stop_fails_or_state_is_not_stopped(tmp_path):
    for index, options in enumerate((
        {"stop_fail": True}, {"active_state": "unknown"}, {"active_state": "active"},
    )):
        case = tmp_path / str(index)
        case.mkdir()
        result, destination, log = _run_installer_with_systemctl_stubs(
            case, restart_fail=True, **options,
        )
        assert result.returncode != 0
        assert destination.exists()
        assert "disable binance-control-api.service" not in (log.read_text() if log.exists() else "")


def test_control_api_installer_retains_unit_when_disable_fails(tmp_path):
    result, destination, log = _run_installer_with_systemctl_stubs(
        tmp_path, restart_fail=True, disable_fail=True,
    )
    assert result.returncode != 0
    assert destination.exists()
    assert "disable binance-control-api.service" in log.read_text()


def test_control_api_installer_does_not_remove_replaced_unit_during_cleanup(tmp_path):
    result, destination, log = _run_installer_with_systemctl_stubs(
        tmp_path, restart_fail=True, mutate_unit=True,
    )
    assert result.returncode != 0
    assert destination.exists()
    assert destination.read_text() == "foreign replacement\n"
