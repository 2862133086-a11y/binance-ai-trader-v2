"""资金费历史归档systemd服务隔离配置测试。"""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_funding_history_archive_service_is_isolated_and_public_data_only():
    unit = (
        ROOT / "deploy" / "systemd"
        / "binance-funding-history-archive.service"
    ).read_text(encoding="utf-8")

    assert "User=binance-funding-archive" in unit
    assert "Group=binance-funding-archive" in unit
    assert "StateDirectory=binance-funding-archive" in unit
    assert "StateDirectoryMode=0700" in unit
    assert "UMask=0007" in unit
    assert "SupplementaryGroups=binance-archive-coordination" in unit
    assert "Environment=ARCHIVE_ACTIVITY_LOCK_DATABASE=/var/lib/binance-archive-coordination/archive_activity.sqlite3" in unit
    assert (
        "ExecStart=/opt/binance-ai-trader-v2/.venv/bin/python "
        "-m backend.market_data.funding_arbitrage_history_runtime"
    ) in unit
    assert "Restart=on-failure" in unit
    assert "StartLimitBurst=3" in unit
    assert "NoNewPrivileges=true" in unit
    assert "ProtectSystem=strict" in unit
    assert "ProtectHome=true" in unit
    assert "CapabilityBoundingSet=" in unit
    assert "ReadWritePaths=/var/lib/binance-funding-archive /var/lib/binance-archive-coordination" in unit
    assert "BINANCE_API_KEY" not in unit
    assert "BINANCE_API_SECRET" not in unit
    assert "LIVE_TRADING_ENABLED" not in unit


def test_funding_history_archive_service_has_explicit_enable_gate_in_env_example():
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "# FUNDING_HISTORY_ARCHIVE_ENABLED=false" in env
    assert "# FUNDING_HISTORY_ARCHIVE_SYMBOLS=BTCUSDT,ETHUSDT" in env
    assert "# FUNDING_HISTORY_ARCHIVE_MAX_PAGES=5" in env
