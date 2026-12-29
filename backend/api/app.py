"""只读优先的Paper Trading FastAPI控制接口。"""

from __future__ import annotations

import time
from ipaddress import ip_address
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from typing import Callable

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse

from backend.api.rate_limit import InMemoryTokenBucketRateLimiter
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.middleware.cors import CORSMiddleware
from backend.trading.ai_review_report import generate_ai_review_report
from backend.market_data.alert_audit_log import AlertAuditError
from backend.market_data.cross_market_context import compare_synchronized_markets




def _login_client_key(request, trusted_proxy_ips):
    remote = request.client.host if request.client and request.client.host else "unknown"
    try:
        remote_ip = str(ip_address(remote))
    except ValueError:
        return remote
    if remote_ip not in trusted_proxy_ips:
        return remote_ip
    forwarded = request.headers.get("x-forwarded-for", "")
    for candidate in reversed(forwarded.split(",")):
        try:
            return str(ip_address(candidate.strip()))
        except ValueError:
            continue
    return remote_ip

class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


class PauseRequest(BaseModel):
    reason: str = Field(default="operator pause", min_length=1, max_length=256)


class EmergencyCloseRequest(BaseModel):
    reason: str = Field(
        default="operator emergency close",
        min_length=1,
        max_length=256,
    )


class AlertReviewRequest(BaseModel):
    note: str = Field(default="", max_length=512)


class AlertResolveRequest(BaseModel):
    note: str = Field(min_length=1, max_length=512)


class ResearchApprovalRequest(BaseModel):
    strategy_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    candidate_version: int = Field(gt=0, strict=True)
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    price_market: str = Field(pattern=r"^(spot|perpetual)$")
    approval_note: str = Field(min_length=1, max_length=1000)


class ResearchRejectRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


def create_app(
    *,
    service=None,
    runtime_status_provider: Callable[[], dict] | None = None,
    funding_history_store=None,
    unified_portfolio_ledger=None,
    paper_order_state_store=None,
    paper_account_key="paper-main",
    alert_audit_log=None,
    research_queue=None,
    strategy_registry=None,
    research_dataset_store=None,
    equity_market_data_provider=None,
    allowed_hosts=None,
    cors_origins=None,
    write_allowed_origin=None,
    rate_limit_requests_per_window=120,
    rate_limit_window_seconds=60.0,
    rate_limit_max_clients=10_000,
    auth_manager=None,
    authentication_required=False,
    trusted_proxy_ips=("127.0.0.1", "::1"),
):
    """创建注入式API；没有服务实例时，业务接口返回503而不是模拟成功。"""
    if authentication_required and auth_manager is None:
        raise ValueError("Paper API authentication is required but not configured")
    trusted_proxies = {str(ip_address(item)) for item in trusted_proxy_ips}
    app = FastAPI(
        title="Binance AI Trader Paper API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    @app.exception_handler(RequestValidationError)
    async def redact_validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": "请求参数无效"})

    hosts = allowed_hosts or ["localhost", "127.0.0.1", "testserver"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    origins = cors_origins or []
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=False,
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
        )

    from backend.api.auth import LoginAttemptLimiter
    login_limiter = LoginAttemptLimiter()

    limiter = InMemoryTokenBucketRateLimiter(
        requests_per_window=rate_limit_requests_per_window,
        window_seconds=rate_limit_window_seconds,
        max_clients=rate_limit_max_clients,
    )

    if write_allowed_origin:
        allowed_write_origin = write_allowed_origin.rstrip("/")

        @app.middleware("http")
        async def enforce_same_origin_writes(request, call_next):
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                origin = request.headers.get("origin")
                fetch_site = request.headers.get("sec-fetch-site", "").lower()
                content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if origin != allowed_write_origin:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "跨站或缺少来源的写请求已拒绝"},
                    )
                if fetch_site and fetch_site != "same-origin":
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "仅允许同源写请求"},
                    )
                if content_type != "application/json":
                    return JSONResponse(
                        status_code=415,
                        content={"detail": "写请求仅接受 application/json"},
                    )
            return await call_next(request)

    @app.middleware("http")
    async def limit_login_request_size(request: Request, call_next):
        if request.url.path == "/api/v1/auth/login":
            raw_length = request.headers.get("content-length")
            if raw_length is not None:
                try:
                    content_length = int(raw_length)
                except ValueError:
                    return JSONResponse(status_code=400, content={"detail": "请求长度无效"}, headers={"Cache-Control": "no-store"})
                if content_length < 0 or content_length > 8192:
                    return JSONResponse(status_code=413, content={"detail": "登录请求过大"}, headers={"Cache-Control": "no-store"})
            received = 0
            too_large = False
            original_receive = request._receive

            async def limited_receive():
                nonlocal received, too_large
                message = await original_receive()
                if message["type"] == "http.request":
                    body = message.get("body", b"")
                    received += len(body)
                    if received > 8192:
                        too_large = True
                        message = dict(message)
                        message["body"] = b""
                return message

            request._receive = limited_receive
            response = await call_next(request)
            if too_large:
                return JSONResponse(status_code=413, content={"detail": "登录请求过大"}, headers={"Cache-Control": "no-store"})
            return response
        return await call_next(request)

    @app.middleware("http")
    async def enforce_owner_authentication(request: Request, call_next):
        path = request.url.path
        if auth_manager is not None and path.startswith("/api/v1/"):
            if path not in {"/api/v1/auth/login", "/api/v1/auth/session"}:
                session = auth_manager.verify_session(request.cookies.get("__Host-paper_session"))
                if session is None:
                    return JSONResponse(status_code=401, content={"detail": "需要登录"}, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
                if request.method in {"POST", "PUT", "PATCH", "DELETE"} and not auth_manager.verify_csrf(session, request.headers.get("X-CSRF-Token")):
                    return JSONResponse(status_code=403, content={"detail": "CSRF验证失败"}, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
        response = await call_next(request)
        if path.startswith("/api/v1/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.middleware("http")
    async def enforce_api_rate_limit(request, call_next):
        if request.url.path == "/healthz":
            return await call_next(request)
        client_key = request.client.host if request.client and request.client.host else "unknown"
        allowed, retry_after = limiter.allow(client_key)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "请求过于频繁，请稍后重试"},
                headers={
                    "Retry-After": str(max(1, int(retry_after + 0.999))),
                    "Cache-Control": "no-store",
                    "Pragma": "no-cache",
                },
            )
        return await call_next(request)

    # Protect every API path, including routes added in the future. The production
    # server requires an AuthManager; direct factory use without one is retained
    # for isolated unit tests and dependency injection.
    def require_owner(request: Request):
        if auth_manager is not None and auth_manager.verify_session(request.cookies.get("__Host-paper_session")) is None:
            raise HTTPException(status_code=401, detail="需要登录")
        return "owner"

    def require_read_access(request: Request):
        return require_owner(request)

    def require_private_read_access(request: Request):
        return require_owner(request)

    def require_admin_access(request: Request):
        return require_owner(request)

    def require_alert_operator(request: Request):
        return require_owner(request)

    def require_service():
        if service is None:
            raise HTTPException(status_code=503, detail="PaperTradingService未连接")
        return service

    def require_named_admin_operator(request: Request):
        return require_owner(request)

    @app.post("/api/v1/auth/login")
    def auth_login(payload: LoginRequest, request: Request):
        if auth_manager is None:
            raise HTTPException(status_code=503, detail="认证服务未配置")
        allowed_origin = (write_allowed_origin or "").rstrip("/")
        if not allowed_origin or request.headers.get("origin") != allowed_origin:
            raise HTTPException(status_code=403, detail="登录来源验证失败")
        client = _login_client_key(request, trusted_proxies)
        allowed, retry_after = login_limiter.allow_attempt(client)
        if not allowed:
            raise HTTPException(status_code=429, detail="登录尝试过多，请稍后重试", headers={"Retry-After": str(retry_after)})
        if not auth_manager.verify_password(payload.password):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        login_limiter.succeeded(client)
        token, csrf = auth_manager.create_session()
        response = JSONResponse({"authenticated": True, "csrf_token": csrf})
        response.set_cookie("__Host-paper_session", token, max_age=auth_manager.session_ttl, httponly=True, secure=True, samesite="lax", path="/")
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/v1/auth/session")
    def auth_session(request: Request):
        session = auth_manager.verify_session(request.cookies.get("__Host-paper_session")) if auth_manager else None
        if session is None:
            return {"authenticated": False}
        return {"authenticated": True, "csrf_token": session["csrf"]}

    @app.post("/api/v1/auth/logout")
    def auth_logout(request: Request):
        session = auth_manager.verify_session(request.cookies.get("__Host-paper_session")) if auth_manager else None
        if session is not None:
            auth_manager.revoke_session(session)
        response = JSONResponse({"authenticated": False})
        response.delete_cookie("__Host-paper_session", path="/", secure=True, httponly=True, samesite="lax")
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "mode": "paper_only"}

    @app.get("/api/v1/paper/ledger/reconciliation")
    def paper_ledger_reconciliation(_operator=Depends(require_admin_access)):
        if unified_portfolio_ledger is None or paper_order_state_store is None:
            raise HTTPException(status_code=503, detail="统一模拟账本或订单状态存储未连接")
        try:
            ledger_report = unified_portfolio_ledger.audit_integrity()
            reference_report = unified_portfolio_ledger.audit_paper_references(
                paper_order_state_store, account_key=paper_account_key,
            )
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail=f"账本对账暂不可用：{type(error).__name__}",
            ) from None
        issues = list(ledger_report.get("issues", [])) + list(reference_report.get("issues", []))
        healthy = (
            ledger_report.get("status") == "healthy"
            and ledger_report.get("new_entries_allowed") is True
            and reference_report.get("status") == "healthy"
            and reference_report.get("new_entries_allowed") is True
        )
        return {
            "status": "healthy" if healthy else "reconciliation_required",
            "account_key": paper_account_key,
            "ledger": ledger_report,
            "paper_references": reference_report,
            "issue_count": len(issues),
            "new_entries_allowed": healthy,
            "atomic_strategy_position_integration": reference_report.get(
                "atomic_strategy_position_integration", False,
            ),
            "cross_database_atomicity": reference_report.get("cross_database_atomicity", False),
            "read_only": True,
            "paper_only": True,
        }

    @app.get("/api/v1/research/jobs")
    def list_research_jobs(
        status: str | None = None,
        limit: int = 20,
        _operator=Depends(require_named_admin_operator),
    ):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise HTTPException(status_code=400, detail="研究作业列表limit必须在1到20之间")
        if research_queue is None:
            raise HTTPException(status_code=503, detail="研究作业队列未连接")
        try:
            jobs = research_queue.list_jobs(status=status, limit=limit)
        except ValueError:
            raise HTTPException(status_code=400, detail="研究作业查询参数无效") from None
        return {"count": len(jobs), "jobs": jobs}

    @app.post("/api/v1/research/jobs/{job_id}/approve")
    def approve_research_job(
        job_id: str,
        request: ResearchApprovalRequest,
        operator_id=Depends(require_named_admin_operator),
    ):
        if research_queue is None:
            raise HTTPException(status_code=503, detail="研究作业队列未连接")
        if strategy_registry is None or research_dataset_store is None:
            raise HTTPException(status_code=503, detail="研究策略注册表或数据集存储未连接")
        try:
            result = research_queue.approve_for_backtest(
                job_id,
                approved_by=operator_id,
                strategy_id=request.strategy_id,
                candidate_version=request.candidate_version,
                dataset_sha256=request.dataset_sha256,
                price_market=request.price_market,
                strategy_registry=strategy_registry,
                dataset_store=research_dataset_store,
                approval_note=request.approval_note,
            )
        except RuntimeError:
            raise HTTPException(status_code=409, detail="研究作业状态冲突或审批失败") from None
        except ValueError:
            raise HTTPException(status_code=400, detail="研究审批参数无效") from None
        return result

    @app.post("/api/v1/research/jobs/{job_id}/reject")
    def reject_research_job(
        job_id: str,
        request: ResearchRejectRequest,
        operator_id=Depends(require_named_admin_operator),
    ):
        if research_queue is None:
            raise HTTPException(status_code=503, detail="研究作业队列未连接")
        try:
            return research_queue.reject(
                job_id,
                rejected_by=operator_id,
                reason=request.reason,
            )
        except RuntimeError:
            raise HTTPException(status_code=409, detail="研究作业状态冲突或拒绝失败") from None
        except ValueError:
            raise HTTPException(status_code=400, detail="研究拒绝参数无效") from None

    @app.get("/api/v1/runtime/status")
    def runtime_status(
        _authenticated=Depends(require_private_read_access),
    ):
        if runtime_status_provider is not None:
            status = runtime_status_provider()
        elif service is not None:
            status = {
                "status": "service_attached",
                "mode": "paper_only",
            }
        else:
            status = {
                "status": "disconnected",
                "mode": "paper_only",
                "runtime_connected": False,
                "reason": "runtime_not_started",
            }
        if not isinstance(status, dict):
            raise HTTPException(status_code=503, detail="运行状态源返回格式无效")
        return status

    @app.get("/api/v1/equities/quotes")
    def equity_quotes(
        symbols: str = "SPY,QQQ,DIA,IWM,TLT,GLD,USO,XLF,XLK,NVDA,AAPL,MSFT,AMZN,META,TSLA",
        _authenticated=Depends(require_read_access),
    ):
        if equity_market_data_provider is None:
            raise HTTPException(status_code=503, detail="美股行情数据源未配置")
        if not isinstance(symbols, str) or not symbols or len(symbols) > 512:
            raise HTTPException(status_code=422, detail="美股代码参数无效")
        requested = [item.strip().upper() for item in symbols.split(",")]
        if not 1 <= len(requested) <= 30 or len(set(requested)) != len(requested):
            raise HTTPException(status_code=422, detail="美股代码数量必须为1到30且不能重复")
        try:
            return equity_market_data_provider.get_latest_quotes(requested)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        except Exception:
            raise HTTPException(status_code=502, detail="美股行情暂不可用；未使用旧行情替代") from None

    @app.get("/api/v1/market-data/cross-market-context")
    def cross_market_context(
        crypto_symbol: str = "BTCUSDT",
        equity_symbol: str = "SPY",
        interval: str = "5m",
        limit: int = 60,
        _authenticated=Depends(require_read_access),
        current_service=Depends(require_service),
    ):
        if equity_market_data_provider is None:
            raise HTTPException(status_code=503, detail="美股行情数据源未配置")
        interval_map = {"5m": ("5Min", 300_000), "15m": ("15Min", 900_000), "1h": ("1Hour", 3_600_000)}
        if interval not in interval_map or isinstance(limit, bool) or not isinstance(limit, int) or not 20 <= limit <= 200:
            raise HTTPException(status_code=422, detail="跨市场分析仅支持5m/15m/1h，limit必须为20到200")
        try:
            kline_provider = getattr(current_service, "kline_provider", None)
            fetch_crypto = getattr(kline_provider, "fetch_klines", None)
            if not callable(fetch_crypto):
                raise RuntimeError("加密市场K线provider不可用")
            crypto_rows = fetch_crypto(crypto_symbol, interval=interval, limit=limit)
            if not isinstance(crypto_rows, list) or len(crypto_rows) < 2:
                raise ValueError("加密市场K线样本不足")
            interval_name, interval_ms = interval_map[interval]
            start_ms = crypto_rows[0].get("open_time")
            if isinstance(start_ms, bool) or not isinstance(start_ms, int) or start_ms <= 0:
                raise ValueError("加密市场K线起始时间无效")
            now_ms = int(time.time() * 1000)
            start = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            end = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            equity_result = equity_market_data_provider.get_bars(
                [equity_symbol], timeframe=interval_name, start=start, end=end, limit=limit,
            )
            equity_rows = equity_result.get(equity_symbol.strip().upper(), [])
            # Alpaca's latest historical bar can still be forming. Exclude it.
            equity_rows = [
                row for row in equity_rows
                if row.get("open_time", 0) + interval_ms <= now_ms
            ]
            result = compare_synchronized_markets(
                crypto_rows, equity_rows, window=limit,
                minimum_observations=min(20, limit),
            )
            return {
                "crypto_symbol": crypto_symbol.strip().upper(),
                "equity_symbol": equity_symbol.strip().upper(),
                "interval": interval,
                "equity_feed": getattr(equity_market_data_provider, "feed", "unknown"),
                **result,
            }
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        except Exception:
            raise HTTPException(status_code=502, detail="跨市场行情或时间对齐暂不可用；未使用补值或旧数据") from None

    @app.get("/api/v1/market-data/health")
    def market_data_health(
        _authenticated=Depends(require_read_access),
        current_service=Depends(require_service),
    ):
        getter = getattr(current_service, "get_market_data_health", None)
        if not callable(getter):
            raise HTTPException(status_code=503, detail="行情质量监控不可用")
        return getter()

    @app.get("/api/v1/paper/account")
    def paper_account(
        _authenticated=Depends(require_private_read_access),
        current_service=Depends(require_service),
    ):
        trader = getattr(
            getattr(current_service, "trading_engine", None),
            "paper_trader", None,
        )
        getter = getattr(trader, "get_state", None)
        if callable(getter):
            state = getter()
            if not isinstance(state, dict):
                raise HTTPException(status_code=503, detail="模拟账户状态格式无效")
            return state
        if trader is None or not hasattr(trader, "balance"):
            raise HTTPException(status_code=503, detail="模拟账户状态不可用")
        position = getattr(trader, "position", None)
        if is_dataclass(position):
            position = asdict(position)
        control_getter = getattr(
            getattr(current_service, "order_state_store", None),
            "get_account_control", None,
        )
        control = (
            control_getter(current_service.account_key)
            if callable(control_getter) else {}
        )
        return {
            "account_key": current_service.account_key,
            "balance": trader.balance,
            "initial_balance": trader.initial_balance,
            "position": position,
            "bankrupt": trader.bankrupt,
            "history_count": len(trader.history),
            "trading_paused": bool(control.get("paused", False)),
            "control_version": control.get("version"),
        }

    @app.get("/api/v1/funding-arbitrage/opportunities")
    def funding_opportunities(
        lookback_days: int = 7,
        limit: int = 100,
        _authenticated=Depends(require_private_read_access),
    ):
        if funding_history_store is None:
            raise HTTPException(status_code=503, detail="资金费研究历史库未连接")
        if not 1 <= lookback_days <= 3650 or not 1 <= limit <= 500:
            raise HTTPException(status_code=422, detail="查询范围或limit超出允许值")
        now_ms = int(time.time() * 1000)
        try:
            rows = funding_history_store.load_all_opportunity_snapshots(
                start_time_ms=now_ms - lookback_days * 86_400_000,
                end_time_ms=now_ms,
                limit=limit,
            )
        except (ValueError, RuntimeError):
            raise HTTPException(status_code=503, detail="资金费机会查询暂不可用") from None
        return {"count": len(rows), "opportunities": rows}

    @app.get("/api/v1/paper/review")
    def paper_review(
        _authenticated=Depends(require_private_read_access),
        current_service=Depends(require_service),
    ):
        trader = getattr(
            getattr(current_service, "trading_engine", None),
            "paper_trader", None,
        )
        history = getattr(trader, "history", None)
        if not isinstance(history, list):
            raise HTTPException(status_code=503, detail="模拟交易历史不可用")
        try:
            return generate_ai_review_report(history)
        except (ArithmeticError, KeyError, TypeError, ValueError):
            raise HTTPException(
                status_code=422,
                detail="交易历史包含不完整或无效记录，无法生成复盘",
            ) from None

    @app.get("/api/v1/paper/orders")
    def paper_orders(
        _authenticated=Depends(require_private_read_access),
        current_service=Depends(require_service),
    ):
        store = getattr(current_service, "order_state_store", None)
        account_key = getattr(current_service, "account_key", None)
        getter = getattr(store, "list_orders", None)
        if not callable(getter) or not isinstance(account_key, str):
            raise HTTPException(status_code=503, detail="模拟订单查询不可用")
        return {
            "account_key": account_key,
            "orders": getter(account_key=account_key),
        }

    def require_alert_audit():
        if alert_audit_log is None:
            raise HTTPException(status_code=503, detail="告警审计库未连接")
        return alert_audit_log

    @app.get("/api/v1/alerts/audit")
    def alert_audit_events(
        limit: int = 100,
        category: str | None = None,
        delivery_status: str | None = None,
        _authenticated=Depends(require_private_read_access),
        audit=Depends(require_alert_audit),
    ):
        if not 1 <= limit <= 1000:
            raise HTTPException(status_code=422, detail="limit必须在1到1000之间")
        if delivery_status is not None and delivery_status not in {
            "recorded", "delivered", "failed",
        }:
            raise HTTPException(status_code=422, detail="delivery_status无效")
        try:
            events = audit.list_events(
                limit=limit,
                category=category,
                delivery_status=delivery_status,
            )
            return {"count": len(events), "events": events}
        except AlertAuditError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        except Exception:
            raise HTTPException(status_code=503, detail="告警审计查询暂不可用") from None

    @app.get("/api/v1/alerts/audit/{event_id}/reviews")
    def alert_audit_reviews(
        event_id: int,
        _authenticated=Depends(require_private_read_access),
        audit=Depends(require_alert_audit),
    ):
        try:
            return {
                "event_id": event_id,
                "status": audit.review_status(event_id),
                "reviews": audit.list_reviews(event_id),
                "retry_operations": audit.list_retry_operations(event_id),
            }
        except AlertAuditError as error:
            status = 404 if "不存在" in str(error) else 422
            raise HTTPException(status_code=status, detail=str(error)) from None
        except Exception:
            raise HTTPException(status_code=503, detail="告警复核记录暂不可用") from None

    @app.post("/api/v1/alerts/audit/{event_id}/acknowledge")
    def acknowledge_alert(
        event_id: int,
        request: AlertReviewRequest,
        operator_id=Depends(require_alert_operator),
        audit=Depends(require_alert_audit),
    ):
        try:
            return audit.acknowledge(
                event_id, actor=operator_id, note=request.note,
            )
        except AlertAuditError as error:
            status = 404 if "不存在" in str(error) else 409
            raise HTTPException(status_code=status, detail=str(error)) from None
        except Exception:
            raise HTTPException(status_code=503, detail="告警确认记录失败") from None

    @app.post("/api/v1/alerts/audit/{event_id}/resolve")
    def resolve_alert(
        event_id: int,
        request: AlertResolveRequest,
        operator_id=Depends(require_alert_operator),
        audit=Depends(require_alert_audit),
    ):
        try:
            return audit.resolve(
                event_id, actor=operator_id, note=request.note,
            )
        except AlertAuditError as error:
            status = 404 if "不存在" in str(error) else 409
            raise HTTPException(status_code=status, detail=str(error)) from None
        except Exception:
            raise HTTPException(status_code=503, detail="告警解决记录失败") from None

    @app.post("/api/v1/alerts/audit/{event_id}/retry")
    def retry_alert(
        event_id: int,
        operator_id=Depends(require_alert_operator),
        audit=Depends(require_alert_audit),
    ):
        try:
            return audit.retry_failed(event_id, actor=operator_id)
        except AlertAuditError as error:
            status = 404 if "不存在" in str(error) else 409
            raise HTTPException(status_code=status, detail=str(error)) from None
        except Exception:
            # retry_failed已将失败尝试写入审计日志；不向API响应泄露通知服务异常细节。
            raise HTTPException(status_code=502, detail="告警通知重试失败，已保留失败审计记录") from None

    @app.post("/api/v1/paper/pause")
    def pause_entries(
        request: PauseRequest,
        operator_id=Depends(require_admin_access),
        current_service=Depends(require_service),
    ):
        action = getattr(current_service, "pause_new_entries", None)
        if not callable(action):
            raise HTTPException(status_code=503, detail="暂停控制不可用")
        try:
            return action(reason=request.reason, actor=operator_id)
        except Exception as error:
            raise HTTPException(status_code=409, detail="操作冲突或持久化失败") from None

    @app.post("/api/v1/paper/resume")
    def resume_entries(
        operator_id=Depends(require_admin_access),
        current_service=Depends(require_service),
    ):
        action = getattr(current_service, "resume_new_entries", None)
        if not callable(action):
            raise HTTPException(status_code=503, detail="恢复控制不可用")
        try:
            return action(actor=operator_id)
        except Exception as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

    @app.post("/api/v1/paper/emergency-close")
    def emergency_close(
        request: EmergencyCloseRequest,
        operator_id=Depends(require_admin_access),
        current_service=Depends(require_service),
    ):
        action = getattr(current_service, "emergency_close_position", None)
        if not callable(action):
            raise HTTPException(status_code=503, detail="紧急模拟平仓控制不可用")
        try:
            result = action(reason=request.reason, actor=operator_id)
        except Exception as error:
            raise HTTPException(status_code=409, detail="紧急模拟平仓操作失败") from None
        if not isinstance(result, dict):
            raise HTTPException(status_code=503, detail="紧急模拟平仓返回格式无效")
        return result

    return app


app = create_app()
