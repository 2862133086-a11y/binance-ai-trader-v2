import pytest

from backend.security.runtime_mode import enforce_paper_only_mode


def test_runtime_mode_defaults_to_paper():
    assert enforce_paper_only_mode({}) == "paper"


@pytest.mark.parametrize("mode", ["testnet", "live", "LIVE", "production", "", "paper-live"])
def test_runtime_mode_rejects_unimplemented_modes(mode):
    with pytest.raises(RuntimeError, match="仅支持"):
        enforce_paper_only_mode({"TRADING_MODE": mode})


@pytest.mark.parametrize("enabled", ["true", "1", "yes", "on", "TRUE"])
def test_runtime_mode_rejects_live_trading_flag(enabled):
    with pytest.raises(RuntimeError, match="禁止"):
        enforce_paper_only_mode({
            "TRADING_MODE": "paper",
            "LIVE_TRADING_ENABLED": enabled,
        })


@pytest.mark.parametrize("disabled", ["false", "0", "no", "off", ""])
def test_runtime_mode_accepts_explicitly_disabled_live_flag(disabled):
    assert enforce_paper_only_mode({
        "TRADING_MODE": "paper",
        "LIVE_TRADING_ENABLED": disabled,
    }) == "paper"


def test_gitignore_excludes_environment_files_but_allows_example():
    from pathlib import Path

    content = (Path(__file__).resolve().parents[1] / ".gitignore").read_text()
    assert ".env" in content
    assert ".env.*" in content
    assert "!.env.example" in content


def test_environment_example_contains_only_blank_credentials():
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / ".env.example"
    content = path.read_text()
    assert "TRADING_MODE=paper" in content
    assert "LIVE_TRADING_ENABLED=false" in content
    assert "BINANCE_API_KEY=" in content
    assert "BINANCE_API_SECRET=" in content
    for line in content.splitlines():
        if line.startswith(("BINANCE_API_KEY=", "BINANCE_API_SECRET=")):
            assert line.split("=", 1)[1] == ""



def test_paper_trader_constructor_rejects_live_mode(monkeypatch):
    from backend.trading.paper_trader import PaperTrader

    monkeypatch.setenv("TRADING_MODE", "live")
    with pytest.raises(RuntimeError, match="仅支持"):
        PaperTrader()


def test_funding_arbitrage_paper_trader_constructor_rejects_live_mode(monkeypatch):
    from backend.trading.funding_arbitrage_paper_trader import (
        FundingArbitragePaperTrader,
    )

    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    with pytest.raises(RuntimeError, match="禁止"):
        FundingArbitragePaperTrader()



def test_runtime_mode_logs_explicit_paper_status(caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="backend.security.runtime_mode"):
        assert enforce_paper_only_mode({}) == "paper"
    assert "PAPER" in caplog.text
    assert "实盘交易已禁用" in caplog.text
