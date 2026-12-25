"""API启动失败时的运行线程和数据库资源清理测试。"""
import threading

import pytest

from backend.api import server


def test_invalid_server_config_does_not_start_runtime_and_closes_store(tmp_path, monkeypatch):
    state = {"runtime_started": False, "runtime_closed": False, "store_closed": False}

    class Runtime:
        def __init__(self, _config):
            self.service = object()
            self.stop_event = threading.Event()
            self.active_strategy = None

        def run(self):
            state["runtime_started"] = True
            return {}

        def status_snapshot(self):
            return {"status": "running"}

        def shutdown_before_start(self):
            state["runtime_closed"] = True
            return True

    class Store:
        def __init__(self, _path, **_kwargs):
            pass

        def close(self):
            state["store_closed"] = True

    monkeypatch.setattr(server, "install_secret_redaction", lambda: None)
    monkeypatch.setattr(server.PaperRuntimeConfig, "from_env", staticmethod(lambda: object()))
    monkeypatch.setattr(server, "PaperTradingRuntime", Runtime)
    monkeypatch.setattr(server, "FundingArbitrageHistoryStore", Store)
    monkeypatch.setattr(server, "create_app", lambda **_kwargs: object())
    monkeypatch.setenv("PAPER_API_KEYS", "r" * 32)
    monkeypatch.setenv("PAPER_ADMIN_OPERATOR_KEYS", '{"risk-operator":"' + "o" * 32 + '"}')
    monkeypatch.setenv("PAPER_ALERT_OPERATOR_KEYS", "")
    monkeypatch.setenv("API_PORT", "not-a-port")
    monkeypatch.setenv("FUNDING_RESEARCH_DB_PATH", str(tmp_path / "funding.sqlite3"))

    with pytest.raises(ValueError):
        server.main()

    assert state["runtime_started"] is False
    assert state["runtime_closed"] is True
    assert state["store_closed"] is True
