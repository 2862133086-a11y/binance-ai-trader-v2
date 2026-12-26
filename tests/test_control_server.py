"""独立控制API入口的配置和启动安全测试。"""
import pytest
from fastapi.testclient import TestClient

from backend.api import control_server


def valid_env(**overrides):
    env = {
        "API_HOST": "127.0.0.1",
        "API_PORT": "8000",
        "API_LOG_LEVEL": "info",
    }
    env.update(overrides)
    return env


def test_control_app_is_disconnected_and_read_only_without_api_keys():
    app, settings = control_server.create_control_app(valid_env())
    client = TestClient(app, base_url="http://127.0.0.1")
    status = client.get("/api/v1/runtime/status")
    assert status.status_code == 200
    assert status.json()["status"] == "disconnected"
    assert status.json()["runtime_connected"] is False
    assert status.json()["mode"] == "paper_only"
    assert client.post("/api/v1/paper/pause", json={"reason": "test"}).status_code == 503
    assert settings == {"host": "127.0.0.1", "port": 8000, "log_level": "info"}


def test_control_app_rejects_non_loopback_bind_and_invalid_port():
    with pytest.raises(ValueError, match="固定为127.0.0.1"):
        control_server.create_control_app(valid_env(API_HOST="0.0.0.0"))
    with pytest.raises(ValueError, match="1到65535"):
        control_server.create_control_app(valid_env(API_PORT="65536"))


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "http://dashboard.example.com",
        "https://dashboard.example.com/path",
        "https://user:password@dashboard.example.com",
        "https://dashboard.example.com:99999",
        "https://dashboard.example.com?next=evil",
    ],
)
def test_control_app_rejects_unsafe_cors_origins(origin):
    with pytest.raises(ValueError, match="只允许精确的HTTPS源"):
        control_server.create_control_app(valid_env(API_CORS_ORIGINS=origin))


def test_control_app_accepts_exact_https_cors_origin():
    app, _ = control_server.create_control_app(valid_env(
        API_CORS_ORIGINS="https://dashboard.example.com",
    ))
    assert app is not None


def test_control_app_rejects_invalid_log_level():
    with pytest.raises(ValueError, match="日志级别"):
        control_server.create_control_app(valid_env(API_LOG_LEVEL="verbose"))


def test_main_starts_only_single_loopback_worker_without_reload(monkeypatch):
    calls = []
    redaction_calls = []
    monkeypatch.setattr(
        control_server, "install_secret_redaction",
        lambda: redaction_calls.append(True),
    )
    monkeypatch.setattr(
        control_server, "create_control_app",
        lambda: ("app-instance", {
            "host": "127.0.0.1", "port": 8123, "log_level": "warning",
        }),
    )
    monkeypatch.setattr(
        control_server.uvicorn, "run",
        lambda app, **kwargs: calls.append((app, kwargs)),
    )
    control_server.main()
    assert redaction_calls == [True]
    assert calls == [("app-instance", {
        "host": "127.0.0.1",
        "port": 8123,
        "workers": 1,
        "reload": False,
        "log_level": "warning",
        "proxy_headers": False,
    })]


def test_main_converts_invalid_configuration_to_system_exit(monkeypatch):
    monkeypatch.setattr(control_server, "install_secret_redaction", lambda: None)
    monkeypatch.setattr(
        control_server, "create_control_app",
        lambda: (_ for _ in ()).throw(ValueError("API_HOST配置错误")),
    )
    with pytest.raises(SystemExit, match="控制API配置错误"):
        control_server.main()


def test_control_api_rate_limit_blocks_excess_requests_but_keeps_liveness():
    app, _ = control_server.create_control_app(valid_env(
        PAPER_API_RATE_LIMIT_REQUESTS="1",
        PAPER_API_RATE_LIMIT_WINDOW_SECONDS="60",
    ))
    client = TestClient(app, base_url="http://127.0.0.1")
    first = client.get("/api/v1/runtime/status")
    second = client.get("/api/v1/runtime/status")
    health = client.get("/healthz")
    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "mode": "paper_only"}
