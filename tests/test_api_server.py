"""API启动安全门禁与运行状态脱敏测试。"""
import pytest

from backend.api import server
from backend.api.auth import AuthenticationConfigurationError
from backend.api.server import _runtime_error_status, _safe_runtime_result


def test_invalid_listener_config_is_rejected_before_runtime_or_database_creation(monkeypatch):
    state = {"runtime_constructed": False, "store_constructed": False}
    monkeypatch.setattr(server, "install_secret_redaction", lambda: None)
    monkeypatch.setattr(server.OwnerAuthManager, "from_env", staticmethod(lambda: object()))

    def forbidden_runtime(_config):
        state["runtime_constructed"] = True
        raise AssertionError("runtime must not be constructed")

    def forbidden_store(*args, **kwargs):
        state["store_constructed"] = True
        raise AssertionError("database must not be opened")

    monkeypatch.setattr(server, "PaperTradingRuntime", forbidden_runtime)
    monkeypatch.setattr(server, "FundingArbitrageHistoryStore", forbidden_store)
    monkeypatch.setenv("API_PORT", "not-a-number")

    with pytest.raises(SystemExit, match="认证或监听配置无效"):
        server.main()

    assert state == {"runtime_constructed": False, "store_constructed": False}


def test_missing_auth_configuration_fails_before_runtime_construction(monkeypatch):
    monkeypatch.setattr(server, "install_secret_redaction", lambda: None)
    monkeypatch.setattr(
        server.OwnerAuthManager, "from_env",
        staticmethod(lambda: (_ for _ in ()).throw(AuthenticationConfigurationError("invalid"))),
    )
    monkeypatch.setattr(
        server, "PaperTradingRuntime",
        lambda _config: pytest.fail("runtime must not be constructed without authentication"),
    )
    with pytest.raises(SystemExit, match="认证或监听配置无效"):
        server.main()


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


