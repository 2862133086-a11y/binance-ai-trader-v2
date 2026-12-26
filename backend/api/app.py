"""只读优先的Paper Trading FastAPI控制接口。"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import asdict, is_dataclass
import os
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Callable

from fastapi import Depends, FastAPI, Header, HTTPException
from starlette.responses import JSONResponse

from backend.api.rate_limit import InMemoryTokenBucketRateLimiter
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.middleware.cors import CORSMiddleware
from backend.trading.ai_review_report import generate_ai_review_report
from backend.market_data.alert_audit_log import AlertAuditError
from backend.market_data.cross_market_context import compare_synchronized_markets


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


def normalize_key_ring(value, fallback=None, label="API_KEYS"):
    """解析最多5把轮换密钥；新密钥与旧密钥可短期并行接受。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        value = fallback
    if value is None or (isinstance(value, str) and not value.strip()):
        return ()
    if isinstance(value, str):
        parts = value.split(",")
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise ValueError(f"{label}必须是逗号分隔字符串或字符串序列")
    if not 1 <= len(parts) <= 5:
        raise ValueError(f"{label}必须包含1到5把密钥")
    keys = []
    for part in parts:
        if not isinstance(part, str):
            raise ValueError(f"{label}中的密钥必须是字符串")
        key = part.strip()
        if len(key) < 24:
            raise ValueError(f"{label}中的每把密钥必须至少24个字符")
        keys.append(key)
    if len(set(keys)) != len(keys):
        raise ValueError(f"{label}不能包含重复密钥")
    return tuple(keys)


def _reject_duplicate_operator_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("PAPER_ALERT_OPERATOR_KEYS不能包含重复操作员ID")
        result[key] = value
    return result


def normalize_operator_keys(value):
    """解析并验证告警操作员ID到独立Bearer密钥的映射。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value, object_pairs_hook=_reject_duplicate_operator_json_keys)
        except json.JSONDecodeError:
            raise ValueError("PAPER_ALERT_OPERATOR_KEYS必须是JSON对象") from None
    if not isinstance(value, dict) or not 1 <= len(value) <= 100:
        raise ValueError("操作员密钥映射必须包含1到100个条目")
    normalized = {}
    seen_secrets = set()
    for operator_id, operator_secret in value.items():
        if (
            not isinstance(operator_id, str)
            or not operator_id
            or len(operator_id) > 64
            or any(
                not (char.isascii() and (char.isalnum() or char in "_.@-"))
                for char in operator_id
            )
        ):
            raise ValueError("操作员密钥映射包含无效操作员ID")
        if not isinstance(operator_secret, str) or len(operator_secret) < 24:
            raise ValueError("每个操作员密钥必须至少24个字符")
        if operator_secret in seen_secrets:
            raise ValueError("不同操作员必须使用不同密钥")
        normalized[operator_id] = operator_secret
        seen_secrets.add(operator_secret)
    return normalized


def _bearer_matches(authorization, expected):
    if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
        return False
    supplied = authorization[7:]
    return bool(supplied) and hmac.compare_digest(supplied, expected)


def _bearer_matches_any(authorization, expected_keys):
    if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
        return False
    supplied = authorization[7:]
    if not supplied:
        return False
    matched = False
    for expected in expected_keys:
        matched = hmac.compare_digest(supplied, expected) | matched
    return matched


def create_app(
    *,
    service=None,
    runtime_status_provider: Callable[[], dict] | None = None,
    api_key=None,
    admin_key=None,
    api_keys=None,
    admin_keys=None,
    operator_keys=None,
    admin_operator_keys=None,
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
    rate_limit_requests_per_window=120,
    rate_limit_window_seconds=60.0,
    rate_limit_max_clients=10_000,
):
    """创建注入式API；没有服务实例时，业务接口返回503而不是模拟成功。"""
    if api_key is not None and api_keys is not None:
        raise ValueError("api_key与api_keys不能同时设置")
    if admin_key is not None and admin_keys is not None:
        raise ValueError("admin_key与admin_keys不能同时设置")
    if api_keys is not None:
        expected_api_keys = normalize_key_ring(api_keys, label="PAPER_API_KEYS")
    elif api_key is not None:
        expected_api_keys = normalize_key_ring(api_key, label="PAPER_API_KEY")
    else:
        expected_api_keys = normalize_key_ring(
            os.getenv("PAPER_API_KEYS"),
            os.getenv("PAPER_API_KEY"),
            "PAPER_API_KEYS",
        )
    if admin_keys is not None:
        expected_admin_keys = normalize_key_ring(admin_keys, label="PAPER_ADMIN_KEYS")
    elif admin_key is not None:
        expected_admin_keys = normalize_key_ring(admin_key, label="PAPER_ADMIN_KEY")
    else:
        expected_admin_keys = normalize_key_ring(
            os.getenv("PAPER_ADMIN_KEYS"),
            os.getenv("PAPER_ADMIN_KEY"),
            "PAPER_ADMIN_KEYS",
        )
    if any(
        hmac.compare_digest(read_key, admin_secret)
        for read_key in expected_api_keys
        for admin_secret in expected_admin_keys
    ):
        raise ValueError("PAPER_API_KEYS与PAPER_ADMIN_KEYS必须使用不同密钥")

    if operator_keys is not None:
        operator_keys = normalize_operator_keys(operator_keys)
        for operator_secret in operator_keys.values():
            if any(hmac.compare_digest(operator_secret, key) for key in expected_api_keys):
                raise ValueError("操作员密钥不能与PAPER_API_KEY相同（包括PAPER_API_KEYS密钥环）")
            if any(hmac.compare_digest(operator_secret, key) for key in expected_admin_keys):
                raise ValueError("操作员密钥不能与PAPER_ADMIN_KEY相同（包括PAPER_ADMIN_KEYS密钥环）")
        # Snapshot credentials at app construction; caller mutation must not
        # silently add, remove, or reassign audited operator identities.
        operator_keys = MappingProxyType(dict(operator_keys))

    if admin_operator_keys is not None:
        admin_operator_keys = normalize_operator_keys(admin_operator_keys)
        for operator_secret in admin_operator_keys.values():
            if any(hmac.compare_digest(operator_secret, key) for key in expected_api_keys):
                raise ValueError("管理员操作员密钥不能与只读API密钥复用")
            if any(hmac.compare_digest(operator_secret, key) for key in expected_admin_keys):
                raise ValueError("管理员操作员密钥不能与共享管理员密钥复用")
            if operator_keys and any(
                hmac.compare_digest(operator_secret, key)
                for key in operator_keys.values()
            ):
                raise ValueError("管理员操作员密钥不能与告警操作员密钥复用")
        admin_operator_keys = MappingProxyType(dict(admin_operator_keys))

    app = FastAPI(
        title="Binance AI Trader Paper API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    hosts = allowed_hosts or ["localhost", "127.0.0.1", "testserver"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    origins = cors_origins or []
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=False,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "X-Operator-ID"],
        )

    limiter = InMemoryTokenBucketRateLimiter(
        requests_per_window=rate_limit_requests_per_window,
        window_seconds=rate_limit_window_seconds,
        max_clients=rate_limit_max_clients,
    )

    @app.middleware("http")
    async def enforce_api_rate_limit(request, call_next):
        if request.url.path == "/healthz":
            return await call_next(request)
        client_key = (
            request.client.host
            if request.client is not None and request.client.host
            else "unknown"
        )
        # Reverse proxies may make every browser appear as 127.0.0.1.
        # Give only a credential that is actually configured its own bucket;
        # invalid/missing credentials remain grouped by peer address, so
        # random Authorization values cannot allocate unbounded identities.
        authorization = request.headers.get("authorization", "")
        if authorization.startswith("Bearer "):
            supplied = authorization[7:]
            known_keys = (
                *expected_api_keys,
                *expected_admin_keys,
                *(operator_keys or {}).values(),
                *(admin_operator_keys or {}).values(),
            )
            # Compare every configured credential in constant time. This check
            # only chooses a rate-limit bucket, but ordinary tuple membership
            # would still expose which configured key matched by position.
            credential_is_valid = False
            for known_key in known_keys:
                credential_is_valid = hmac.compare_digest(
                    supplied, known_key,
                ) | credential_is_valid
            if credential_is_valid:
                fingerprint = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
                client_key = f"credential:{fingerprint}"
        allowed, retry_after = limiter.allow(client_key)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "请求过于频繁，请稍后重试"},
                headers={"Retry-After": str(max(1, int(retry_after + 0.999)))},
            )
        return await call_next(request)

    def require_read_access(
        authorization: str | None = Header(default=None),
    ):
        if not expected_api_keys:
            raise HTTPException(status_code=503, detail="PAPER_API_KEYS未配置")
        if not _bearer_matches_any(authorization, expected_api_keys):
            raise HTTPException(status_code=401, detail="API认证失败")
        return True

    def require_admin_access(
        authorization: str | None = Header(default=None),
    ):
        if admin_operator_keys:
            matched_operator = None
            for operator_id, operator_secret in admin_operator_keys.items():
                if _bearer_matches(authorization, operator_secret):
                    matched_operator = operator_id
            if matched_operator is None:
                raise HTTPException(status_code=401, detail="管理员操作员认证失败")
            return matched_operator
        if not expected_admin_keys:
            raise HTTPException(status_code=503, detail="PAPER_ADMIN_KEYS未配置")
        if not _bearer_matches_any(authorization, expected_admin_keys):
            raise HTTPException(status_code=401, detail="管理员认证失败")
        # Legacy shared admin credentials cannot prove an individual identity.
        # Never trust a caller-supplied X-Operator-ID for audit attribution.
        return "admin"

    def require_alert_operator(
        authorization: str | None = Header(default=None),
    ):
        if not operator_keys:
            raise HTTPException(status_code=503, detail="告警操作员凭据未配置")
        matched_operator = None
        # 遍历完整映射，避免因匹配项位置不同而暴露操作员密钥顺序。
        for operator_id, operator_secret in operator_keys.items():
            if _bearer_matches(authorization, operator_secret):
                matched_operator = operator_id
        if matched_operator is not None:
            return matched_operator
        raise HTTPException(status_code=401, detail="操作员认证失败")

    def require_service():
        if service is None:
            raise HTTPException(status_code=503, detail="PaperTradingService未连接")
        return service

    def require_named_admin_operator(
        authorization: str | None = Header(default=None),
    ):
        # Research approvals require an individually authenticated human;
        # a shared admin key cannot establish a named approver identity.
        if not admin_operator_keys:
            raise HTTPException(status_code=503, detail="具名研究审批管理员凭据未配置")
        matched_operator = None
        for operator_id, operator_secret in admin_operator_keys.items():
            if _bearer_matches(authorization, operator_secret):
                matched_operator = operator_id
        if matched_operator is None:
            raise HTTPException(status_code=401, detail="研究审批管理员认证失败")
        return matched_operator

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
        _authenticated=Depends(require_read_access),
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
        _authenticated=Depends(require_read_access),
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
        _authenticated=Depends(require_read_access),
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
        _authenticated=Depends(require_read_access),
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
        _authenticated=Depends(require_read_access),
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
        _authenticated=Depends(require_read_access),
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
        _authenticated=Depends(require_read_access),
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
