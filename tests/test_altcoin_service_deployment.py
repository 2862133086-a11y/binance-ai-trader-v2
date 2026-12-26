from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_altcoin_research_unit_is_read_only_and_resource_bounded():
    unit = (
        ROOT / "deploy/systemd/binance-altcoin-research.service"
    ).read_text(encoding="utf-8")

    assert "User=binance-altcoin-research" in unit
    assert "Group=binance-altcoin-research" in unit
    assert "StateDirectory=binance-altcoin-research" in unit
    assert "MemoryMax=384M" in unit
    assert "CPUQuota=35%" in unit
    assert "ProtectSystem=strict" in unit
    assert "ProtectHome=true" in unit
    assert "NoNewPrivileges=true" in unit
    assert "CapabilityBoundingSet=" in unit
    assert "ReadWritePaths=/var/lib/binance-altcoin-research /var/www/paperharbor/research" in unit
    assert "--public-output /var/www/paperharbor/research/altcoin-research.json" in unit
    assert "--interval-seconds 300" in unit
    assert "--max-symbols 20" in unit
    assert "--min-quote-volume 5000000" in unit
    assert "--output /var/lib/binance-altcoin-research/altcoin_scan_history.jsonl" in unit
    assert "PAPER_RUNTIME_EXECUTE=true" not in unit
    assert "LIVE_TRADING_ENABLED=true" not in unit
    assert "API_KEY" not in unit
    assert "SECRET_KEY" not in unit


def test_altcoin_install_script_requires_root_and_existing_deployed_code():
    script = (
        ROOT / "deploy/install_altcoin_research_service.sh"
    ).read_text(encoding="utf-8")

    assert 'if [[ "${EUID}" -ne 0 ]]' in script
    assert 'APP_DIR="/opt/binance-altcoin-research"' in script
    assert 'PYTHON="/usr/bin/python3"' in script
    assert 'if [[ "${1:-}" == "--activate" && "$#" -eq 1 ]]' in script
    assert "systemd-analyze verify" in script
    assert 'cd -- "${APP_DIR}"' in script
    assert "--activate" in script
    assert "systemctl restart binance-altcoin-research.service" in script
    assert "trap rollback_activation EXIT" in script
    assert "ACTIVATION_STARTED=true" in script
    assert "systemctl daemon-reload" in script
    assert "WAS_ACTIVE=true" in script
    assert "rollback_tmp" not in script
    assert 'mktemp "${UNIT_TARGET}.rollback.XXXXXX"' in script
    assert "restore_tmp" in script
    assert "systemctl enable" not in script
    assert 'mktemp "${BACKUP_ROOT}/binance-altcoin-research.service.XXXXXXXX.bak"' in script
    assert "BACKUP_ROOT" in script
    assert "systemctl enable --now" not in script
    assert '@altcoinResearch path /research/altcoin-research.json' in script
    assert 'handle @altcoinResearch {' in script
    assert 'header Cache-Control "no-store"' in script
    assert 'caddy validate --config "${CADDYFILE}"' in script
    assert 'systemctl is-active --quiet caddy' in script
    assert "git reset --hard" not in script
    assert "chmod 777" not in script


def test_isolated_sync_uses_pinned_public_remote_and_disables_git_hooks():
    script = (
        ROOT / "deploy/sync_altcoin_research_dashboard_release.py"
    ).read_text(encoding="utf-8")

    assert '"GIT_CONFIG_NOSYSTEM": "1"' in script
    assert '"core.hooksPath"' in script
    assert '"https://github.com/2862133086-a11y/binance-ai-trader-v2.git"' in script
    assert 'git("fetch", "--no-tags", "origin", PR_REF)' not in script
    assert '"/opt/binance-altcoin-research"' in script
    assert "if snapshot_missing:" in script
    assert "snapshot_path.unlink(missing_ok=True)" in script
    assert "fsync_directory(snapshot_path.parent)" in script


def test_altcoin_install_documentation_matches_explicit_activation_behavior():
    doc = (
        ROOT / "deploy/ALTCOIN_RESEARCH_DASHBOARD.md"
    ).read_text(encoding="utf-8")

    assert "read-only preflight" in doc
    assert "explicit `--activate`" in doc
    assert "does not enable the service" in doc
    assert "restores it if unit installation, verification, `daemon-reload`, or service restart fails" in doc
