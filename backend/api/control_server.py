"""独立、只读优先的Paper控制API进程入口。

本模块不启动交易运行时、不加载交易所凭证，也不创建交易后台线程。
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import uvicorn

from backend.api.app import (
    create_app,
    normalize_key_ring,
    normalize_operator_keys,
)
from backend.security.redaction import install_secret_redaction


_ALLOWED_LOG_LEVELS = frozenset({
    "critical", "error", "warning", "info", "debug", "trace",
})


def _parse_int(env, name, default):
    raw = env.get(name, str(default))
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name}必须是整数") from None


def _parse_bool(env, name, default=False):
    raw = env.get(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized not in {"true", "false"}:
        raise ValueError(f"{name}必须显式设置为true或false")
    return normalized == "true"


def create_control_app(env=None):
    """仅从控制API专用环境变量构建不连接交易服务的FastAPI应用。"""
    env = os.environ if env is None else env

    api_keys = normalize_key_ring(
        env.get("PAPER_API_KEYS"),
        env.get("PAPER_API_KEY"),
        "PAPER_API_KEYS",
    )
    if not api_keys:
        raise ValueError("必须配置PAPER_API_KEYS或PAPER_API_KEY")

    admin_keys = normalize_key_ring(
        env.get("PAPER_ADMIN_KEYS"),
        env.get("PAPER_ADMIN_KEY"),
        "PAPER_ADMIN_KEYS",
    )
    admin_operator_keys = normalize_operator_keys(
        env.get("PAPER_ADMIN_OPERATOR_KEYS")
    )
    alert_operator_keys = normalize_operator_keys(
        env.get("PAPER_ALERT_OPERATOR_KEYS")
    )

    require_individual_admin = _parse_bool(
        env, "PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS", False,
    )
    if require_individual_admin:
        if not admin_operator_keys:
            raise ValueError(
                "PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS=true时必须配置"
                "PAPER_ADMIN_OPERATOR_KEYS"
            )
        if admin_keys:
            raise ValueError(
                "具名管理员模式禁止同时配置共享PAPER_ADMIN_KEYS/PAPER_ADMIN_KEY"
            )
    elif not admin_keys and not admin_operator_keys:
        raise ValueError(
            "必须配置PAPER_ADMIN_KEYS/PAPER_ADMIN_KEY或"
            "PAPER_ADMIN_OPERATOR_KEYS"
        )

    host = env.get("API_HOST", "127.0.0.1").strip()
    if host != "127.0.0.1":
        raise ValueError("API_HOST必须固定为127.0.0.1")

    port = _parse_int(env, "API_PORT", 8000)
    if not 1 <= port <= 65535:
        raise ValueError("API_PORT必须在1到65535之间")

    log_level = env.get("API_LOG_LEVEL", "info").strip().lower()
    if log_level not in _ALLOWED_LOG_LEVELS:
        raise ValueError("API_LOG_LEVEL不是uvicorn支持的日志级别")

    cors_origins = [
        origin.strip()
        for origin in env.get("API_CORS_ORIGINS", "").split(",")
        if origin.strip()
    ]
    for origin in cors_origins:
        try:
            parsed_origin = urlsplit(origin)
            valid_origin = (
                parsed_origin.scheme == "https"
                and bool(parsed_origin.netloc)
                and parsed_origin.hostname is not None
                and (parsed_origin.port is None or 1 <= parsed_origin.port <= 65535)
                and parsed_origin.username is None
                and parsed_origin.password is None
                and parsed_origin.path == ""
                and parsed_origin.query == ""
                and parsed_origin.fragment == ""
                and "*" not in origin
                and origin == f"https://{parsed_origin.netloc}"
            )
        except ValueError:
            valid_origin = False
        if not valid_origin:
            raise ValueError(
                "API_CORS_ORIGINS只允许精确的HTTPS源，不允许通配符、路径或凭据"
            )

    app = create_app(
        service=None,
        runtime_status_provider=lambda: {
            "status": "disconnected",
            "mode": "paper_only",
            "runtime_connected": False,
            "reason": "runtime_not_started",
        },
        api_keys=api_keys,
        admin_keys=admin_keys or None,
        operator_keys=alert_operator_keys,
        admin_operator_keys=admin_operator_keys,
        allowed_hosts=["127.0.0.1"],
        cors_origins=cors_origins,
        rate_limit_requests_per_window=_parse_int(
            env, "PAPER_API_RATE_LIMIT_REQUESTS", 120,
        ),
        rate_limit_window_seconds=float(
            env.get("PAPER_API_RATE_LIMIT_WINDOW_SECONDS", "60")
        ),
        rate_limit_max_clients=_parse_int(
            env, "PAPER_API_RATE_LIMIT_MAX_CLIENTS", 10_000,
        ),
    )
    return app, {"host": host, "port": port, "log_level": log_level}


def main():
    """启动单worker loopback控制API；配置错误时安全失败。"""
    install_secret_redaction()
    try:
        app, settings = create_control_app()
    except (TypeError, ValueError, OverflowError) as error:
        raise SystemExit(f"控制API配置错误：{error}") from None

    uvicorn.run(
        app,
        host=settings["host"],
        port=settings["port"],
        workers=1,
        reload=False,
        log_level=settings["log_level"],
        # Do not trust forwarded headers: any local process can connect to loopback
        # and forge X-Forwarded-For. Proxied clients therefore share one rate-limit bucket.
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
