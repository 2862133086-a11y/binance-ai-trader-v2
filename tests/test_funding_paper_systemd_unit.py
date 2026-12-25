from pathlib import Path


def test_funding_paper_systemd_unit_isolated_and_manual_restart():
    unit = Path("deploy/systemd/binance-funding-paper-runtime.service").read_text(
        encoding="utf-8"
    )

    assert "User=binance-funding-paper" in unit
    assert "StateDirectory=binance-funding-paper" in unit
    assert "TRADING_MODE=paper" in unit
    assert "LIVE_TRADING_ENABLED=false" in unit
    assert "Restart=no" in unit
    assert "ProtectSystem=strict" in unit
    assert "NoNewPrivileges=true" in unit
    assert "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6" in unit
    assert "API_KEY" not in unit
    assert "API_SECRET" not in unit
