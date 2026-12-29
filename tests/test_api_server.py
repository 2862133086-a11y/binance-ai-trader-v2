"""API启动失败时的运行线程和数据库资源清理测试。"""
import base64
import hashlib
import threading
from types import SimpleNamespace

import pytest

from backend.api import server
from backend.api.server import _runtime_error_status, _safe_runtime_result


def test_invalid_server_config_does_not_start_runtime_and_closes_store(tmp_path, monkeypatch):
    state = {
        "runtime_started": False, "runtime_closed": False,
        "store_closed": False, "research_dependencies": {},
    }

    class Runtime:
        def __init__(self, _config):
            self.service = type("Service", (), {
                "account_key": "paper-test",
                "order_state_store": object(),
            })()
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
    monkeypatch.setattr(server.PaperRuntimeConfig, "from_env", staticmethod(lambda: SimpleNamespace(account_key="paper-test")))
    monkeypatch.setattr(server, "PaperTradingRuntime", Runtime)
    class Registry:
        def __init__(self, path, *, approver_keys):
            state["research_dependencies"]["registry"] = (path, approver_keys)

    class Queue:
        def __init__(self, path):
            state["research_dependencies"]["queue"] = path

    class DatasetStore:
        def __init__(self, path):
            state["research_dependencies"]["dataset"] = path

    monkeypatch.setattr(server, "FundingArbitrageHistoryStore", Store)
    monkeypatch.setattr(server, "UnifiedPaperPortfolioLedger", Store)
    monkeypatch.setattr(server, "SQLiteAlertAuditLog", Store)
    monkeypatch.setattr(server, "StrategyRegistry", Registry)
    monkeypatch.setattr(server, "StrategyResearchQueue", Queue)
    monkeypatch.setattr(server, "SynchronizedFundingDatasetStore", DatasetStore)
    monkeypatch.setattr(
        server, "create_app",
        lambda **kwargs: state.update({"app_kwargs": kwargs}) or object(),
    )
    salt = b"0123456789abcdef"
    digest = hashlib.scrypt(b"server-test-password", salt=salt, n=16384, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)
    def encode(value):
        return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")
    monkeypatch.setenv("AUTH_PASSWORD_HASH", f"scrypt$16384$8$1${encode(salt)}${encode(digest)}")
    monkeypatch.setenv("AUTH_SESSION_SECRET", "test-session-secret-that-is-long-enough-123456")
    monkeypatch.setenv("API_PORT", "not-a-number")
    monkeypatch.setenv("FUNDING_RESEARCH_DB_PATH", str(tmp_path / "funding.sqlite3"))
    monkeypatch.setenv("PAPER_STRATEGY_REGISTRY_DB_PATH", str(tmp_path / "registry.sqlite3"))
    monkeypatch.setenv("PAPER_STRATEGY_RESEARCH_QUEUE_DB_PATH", str(tmp_path / "queue.sqlite3"))
    monkeypatch.setenv("PAPER_FUNDING_DATASET_DB_PATH", str(tmp_path / "datasets.sqlite3"))

    with pytest.raises(SystemExit):
        server.main()

    assert state["runtime_started"] is False
    assert state["runtime_closed"] is True
    assert state["store_closed"] is True
    assert state["research_dependencies"]["registry"] == (
        str(tmp_path / "registry.sqlite3"), {},
    )
    assert state["research_dependencies"]["queue"] == str(tmp_path / "queue.sqlite3")
    assert state["research_dependencies"]["dataset"] == str(tmp_path / "datasets.sqlite3")
    assert state["app_kwargs"]["research_queue"] is not None
    assert state["app_kwargs"]["strategy_registry"] is not None
    assert state["app_kwargs"]["research_dataset_store"] is not None
    assert state["app_kwargs"]["authentication_required"] is True
    assert state["app_kwargs"]["auth_manager"] is not None
    assert state["app_kwargs"]["trusted_proxy_ips"] == ("127.0.0.1", "::1")


def test_runtime_status_never_exposes_exception_message_or_embedded_credentials():
    secret_message = "request failed api_key=super-secret-token Authorization: Bearer hidden-token"
    payload = _runtime_error_status(secret_message, {"strategy_id": "trend"})
    serialized = str(payload)
    assert payload["error_code"] == "RuntimeError"
    assert "super-secret-token" not in serialized
    assert "hidden-token" not in serialized
    assert secret_message not in serialized
    assert payload["active_strategy"] == {"strategy_id": "trend"}


def test_runtime_result_removes_internal_exception_strings_from_status():
    result = _safe_runtime_result({
        "status": "runtime_error",
        "mode": "paper_only",
        "background_error": "api_key=background-secret",
        "runtime_error": "Authorization: Bearer runtime-secret",
        "cycles": 4,
    })
    serialized = str(result)
    assert "background-secret" not in serialized
    assert "runtime-secret" not in serialized
    assert "background_error" not in result
    assert "runtime_error" not in result
    assert result["background_error_code"] == "RuntimeError"
    assert result["runtime_error_code"] == "RuntimeError"
    assert result["cycles"] == 4




def test_missing_auth_configuration_fails_before_runtime(monkeypatch):
    monkeypatch.setattr(server, "install_secret_redaction", lambda: None)
    monkeypatch.delenv("AUTH_PASSWORD_HASH", raising=False)
    monkeypatch.delenv("AUTH_SESSION_SECRET", raising=False)
    with pytest.raises(SystemExit, match="Paper API认证配置无效"):
        server.main()
