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
    assert "ReadWritePaths=/var/lib/binance-altcoin-research" in unit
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
    assert 'APP_DIR="/opt/binance-ai-trader-v2"' in script
    assert 'PYTHON="${APP_DIR}/.venv/bin/python"' in script
    assert "systemd-analyze verify" in script
    assert 'cd -- "${APP_DIR}"' in script
    assert "systemctl enable --now binance-altcoin-research.service" in script
    assert "git reset --hard" not in script
    assert "chmod 777" not in script
