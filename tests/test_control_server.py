"""独立控制API入口的配置和启动安全测试。"""
import pytest
from fastapi.testclient import TestClient

from backend.api import control_server


READ_KEY = "r" * 32
ADMIN_KEY = "a" * 32


def valid_env(**overrides):
    env = {
        "PAPER_API_KEYS": READ_KEY,
        "PAPER_ADMIN_KEYS": ADMIN_KEY,
        "API_HOST": "127.0.0.1",
        "API_PORT": "8000",
        "API_LOG_LEVEL": "info",
    }
    env.update(overrides)
    return env


def test_control_app_is_disconnected_and_business_routes_fail_closed():
    app, settings = control_server.create_control_app(valid_env())
    client = TestClient(app, base_url="http://127.0.0.1")

    status = client.get(
        "/api/v1/runtime/status",
        headers={"Authorization": f"Bearer {READ_KEY}"},
    )
    assert status.status_code == 200
    assert status.json()["status"] == "disconnected"
    assert status.json()["runtime_connected"] is False
    assert status.json()["mode"] == "paper_only"

    account = client.get(
        "/api/v1/paper/account",
        headers={"Authorization": f"Bearer {READ_KEY}"},
    )
    assert account.status_code == 503
    assert settings == {"host": "127.0.0.1", "port": 8000, "log_level": "info"}


def test_control_app_requires_read_and_admin_credentials():
    with pytest.raises(ValueError, match="必须配置PAPER_API_KEYS"):
        control_server.create_control_app({
            "PAPER_ADMIN_KEYS": ADMIN_KEY,
        })

    with pytest.raises(ValueError, match="必须配置PAPER_ADMIN_KEYS"):
        control_server.create_control_app({
            "PAPER_API_KEYS": READ_KEY,
        })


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


def test_individual_admin_mode_requires_named_keys_and_forbids_shared_admin():
    with pytest.raises(ValueError, match="必须配置.*PAPER_ADMIN_OPERATOR_KEYS"):
        control_server.create_control_app(valid_env(
            PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS="true",
        ))

    with pytest.raises(ValueError, match="禁止同时配置共享"):
        control_server.create_control_app(valid_env(
            PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS="true",
            PAPER_ADMIN_OPERATOR_KEYS='{"risk":"k-kkkkkkkkkkkkkkkkkkkkkkkk"}',
        ))

    app, _ = control_server.create_control_app(valid_env(
        PAPER_ADMIN_KEYS="",
        PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS="true",
        PAPER_ADMIN_OPERATOR_KEYS='{"risk":"k-kkkkkkkkkkkkkkkkkkkkkkkk"}',
    ))
    assert app is not None


def test_control_app_rejects_ambiguous_boolean_and_invalid_log_level():
    with pytest.raises(ValueError, match="显式设置为true或false"):
        control_server.create_control_app(valid_env(
            PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS="yes",
        ))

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
    monkeypatch.setattr(
        control_server, "install_secret_redaction", lambda: None,
    )
    monkeypatch.setattr(
        control_server, "create_control_app",
        lambda: (_ for _ in ()).throw(ValueError("API_HOST配置错误")),
    )
    with pytest.raises(SystemExit, match="控制API配置错误"):
        control_server.main()


def test_named_admin_and_read_only_credentials_are_route_isolated():
    read_key = "r" * 64
    admin_key = "a" * 64
    app, _ = control_server.create_control_app({
        "PAPER_API_KEYS": read_key,
        "PAPER_ADMIN_OPERATOR_KEYS": '{"risk-admin":"' + admin_key + '"}',
        "PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS": "true",
        "API_HOST": "127.0.0.1",
        "API_PORT": "8000",
        "API_LOG_LEVEL": "info",
    })
    client = TestClient(app, base_url="http://127.0.0.1")

    # A read-only key can inspect runtime status but cannot enter an admin route.
    status = client.get(
        "/api/v1/runtime/status",
        headers={"Authorization": f"Bearer {read_key}"},
    )
    assert status.status_code == 200
    assert status.json()["status"] == "disconnected"

    read_key_admin_attempt = client.get(
        "/api/v1/paper/ledger/reconciliation",
        headers={"Authorization": f"Bearer {read_key}"},
    )
    assert read_key_admin_attempt.status_code == 401

    # The named administrator key is not implicitly a read-only login key.
    admin_read_attempt = client.get(
        "/api/v1/runtime/status",
        headers={"Authorization": f"Bearer {admin_key}"},
    )
    assert admin_read_attempt.status_code == 401

    # The administrator credential authenticates, but disconnected dependencies
    # still fail closed instead of fabricating ledger state or starting runtime.
    admin_route = client.get(
        "/api/v1/paper/ledger/reconciliation",
        headers={"Authorization": f"Bearer {admin_key}"},
    )
    assert admin_route.status_code == 503
    assert admin_route.json()["detail"] == "统一模拟账本或订单状态存储未连接"

def test_control_api_rate_limit_blocks_excess_requests_but_keeps_liveness():
    app, _ = control_server.create_control_app(valid_env(
        PAPER_API_RATE_LIMIT_REQUESTS="1",
        PAPER_API_RATE_LIMIT_WINDOW_SECONDS="60",
    ))
    client = TestClient(app, base_url="http://127.0.0.1")
    headers = {"Authorization": f"Bearer {READ_KEY}"}

    first = client.get("/api/v1/runtime/status", headers=headers)
    second = client.get("/api/v1/runtime/status", headers=headers)
    health = client.get("/healthz")

    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "mode": "paper_only"}

