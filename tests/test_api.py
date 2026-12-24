"""FastAPI控制面认证、权限和模拟账户路由测试。"""

from types import SimpleNamespace
import time

from fastapi.testclient import TestClient

from backend.api.app import create_app


READ_KEY = "r" * 32
ADMIN_KEY = "a" * 32


class FakeService:
    def __init__(self):
        self.account_key = "paper-test"
        self.trading_engine = SimpleNamespace(
            paper_trader=SimpleNamespace(
                get_state=lambda: {
                    "balance": 200.0,
                    "has_open_position": False,
                    "bankrupt": False,
                },
                history=[],
            )
        )
        self.order_state_store = SimpleNamespace(
            list_orders=lambda **kwargs: [{"order_id": "paper-order-1"}]
        )
        self.actions = []

    def get_market_data_health(self):
        return {"status": "healthy", "accepted_count": 10}

    def pause_new_entries(self, *, reason, actor):
        self.actions.append(("pause", reason, actor))
        return {"status": "paused", "actor": actor}

    def resume_new_entries(self, *, actor):
        self.actions.append(("resume", actor))
        return {"status": "active", "actor": actor}


    def emergency_close_position(self, *, reason, actor):
        self.actions.append(("emergency_close", reason, actor))
        return {
            "status": "closed",
            "operator_id": actor,
            "mode": "paper_only",
        }


def auth(key):
    return {"Authorization": f"Bearer {key}"}


def test_health_is_public_but_protected_routes_require_authentication():
    service = FakeService()
    client = TestClient(create_app(
        service=service, api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    assert client.get("/healthz").json() == {
        "status": "ok", "mode": "paper_only",
    }
    assert client.get("/api/v1/paper/account").status_code == 401
    assert client.get(
        "/api/v1/paper/account", headers=auth(READ_KEY),
    ).json()["balance"] == 200.0


def test_read_api_exposes_status_health_account_and_orders():
    service = FakeService()
    client = TestClient(create_app(
        service=service,
        runtime_status_provider=lambda: {"status": "running", "mode": "paper_only"},
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
    ))
    headers = auth(READ_KEY)
    assert client.get("/api/v1/runtime/status", headers=headers).json()["status"] == "running"
    assert client.get("/api/v1/market-data/health", headers=headers).json()["status"] == "healthy"
    orders = client.get("/api/v1/paper/orders", headers=headers).json()
    assert orders["account_key"] == "paper-test"
    assert orders["orders"][0]["order_id"] == "paper-order-1"


def test_only_admin_token_can_pause_or_resume_and_actor_is_audited():
    service = FakeService()
    client = TestClient(create_app(
        service=service, api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    body = {"reason": "manual risk review"}
    assert client.post(
        "/api/v1/paper/pause", headers=auth(READ_KEY), json=body,
    ).status_code == 401
    pause_headers = {
        **auth(ADMIN_KEY),
        "X-Operator-ID": "risk-operator",
    }
    paused = client.post(
        "/api/v1/paper/pause", headers=pause_headers, json=body,
    )
    assert paused.status_code == 200
    assert paused.json()["actor"] == "risk-operator"
    resumed = client.post(
        "/api/v1/paper/resume", headers=pause_headers,
    )
    assert resumed.status_code == 200
    assert service.actions == [
        ("pause", "manual risk review", "risk-operator"),
        ("resume", "risk-operator"),
    ]


def test_api_fails_closed_when_keys_or_service_are_missing():
    missing_key = TestClient(create_app(service=FakeService()))
    assert missing_key.get("/api/v1/paper/account").status_code == 503

    missing_service = TestClient(create_app(
        api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    assert missing_service.get(
        "/api/v1/paper/account", headers=auth(READ_KEY),
    ).status_code == 503


def test_api_rejects_short_secrets_and_missing_operator_identity():
    import pytest

    with pytest.raises(ValueError, match="至少24个字符"):
        create_app(api_key="short")

    client = TestClient(create_app(
        service=FakeService(), api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    assert client.post(
        "/api/v1/paper/pause", headers=auth(ADMIN_KEY),
        json={"reason": "pause"},
    ).status_code == 400


def test_docs_are_disabled_and_untrusted_hosts_are_rejected():
    client = TestClient(create_app(
        service=FakeService(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
        allowed_hosts=["localhost", "testserver"],
    ))
    assert client.get("/docs").status_code == 404
    assert client.get("/healthz", headers={"host": "evil.example"}).status_code == 400


def test_api_and_admin_secrets_must_be_distinct():
    import pytest

    with pytest.raises(ValueError, match="必须使用不同密钥"):
        create_app(api_key=READ_KEY, admin_key=READ_KEY)


def test_api_serializes_actual_paper_trader_dataclass_position():
    from dataclasses import dataclass

    @dataclass
    class Position:
        symbol: str = "BTCUSDT"
        side: str = "long"
        quantity: float = 0.01

    trader = SimpleNamespace(
        balance=198.0,
        initial_balance=200.0,
        position=Position(),
        bankrupt=False,
        history=[{"net_pnl": -2.0}],
    )
    store = SimpleNamespace(
        list_orders=lambda **kwargs: [],
        get_account_control=lambda account_key: {
            "paused": True, "version": 3,
        },
    )
    service = SimpleNamespace(
        account_key="paper-live-object",
        trading_engine=SimpleNamespace(paper_trader=trader),
        order_state_store=store,
        get_market_data_health=lambda: {"status": "healthy"},
    )
    client = TestClient(create_app(
        service=service, api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    response = client.get(
        "/api/v1/paper/account", headers=auth(READ_KEY),
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["position"]["symbol"] == "BTCUSDT"
    assert payload["trading_paused"] is True
    assert payload["history_count"] == 1


def test_api_exposes_evidence_review_report_without_mutating_strategy():
    service = FakeService()
    client = TestClient(create_app(
        service=service, api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    response = client.get("/api/v1/paper/review", headers=auth(READ_KEY))
    assert response.status_code == 200
    payload = response.json()
    assert payload["total_trades"] == 0
    assert payload["strategy_change_recommended"] is False
    assert payload["automatic_strategy_update"] is False


def test_api_exposes_funding_research_opportunities_read_only(tmp_path):
    from backend.market_data.funding_arbitrage_history_store import (
        FundingArbitrageHistoryStore,
    )

    store = FundingArbitrageHistoryStore(tmp_path / "funding.sqlite3")
    now_ms = int(time.time() * 1000)
    store.record_opportunity_snapshot(
        symbol="BTCUSDT",
        evaluated_at_ms=now_ms,
        target_funding_time_ms=now_ms + 8 * 3_600_000,
        payload={
            "evaluation": {"decision": "HOLD"},
            "execution_enabled": False,
        },
    )
    client = TestClient(create_app(
        service=FakeService(),
        funding_history_store=store,
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
    ))
    response = client.get(
        "/api/v1/funding-arbitrage/opportunities",
        headers=auth(READ_KEY),
    )
    assert response.status_code == 200
    assert response.json()["count"] == 1
    store.close()

def test_emergency_close_is_admin_only_and_records_operator_and_reason():
    service = FakeService()
    client = TestClient(create_app(
        service=service, api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    body = {"reason": "manual risk shutdown"}
    assert client.post(
        "/api/v1/paper/emergency-close",
        headers=auth(READ_KEY),
        json=body,
    ).status_code == 401
    assert client.post(
        "/api/v1/paper/emergency-close",
        headers=auth(ADMIN_KEY),
        json=body,
    ).status_code == 400

    headers = {**auth(ADMIN_KEY), "X-Operator-ID": "risk-operator"}
    response = client.post(
        "/api/v1/paper/emergency-close",
        headers=headers,
        json=body,
    )

    assert response.status_code == 200
    assert response.json() == {
        "status": "closed",
        "operator_id": "risk-operator",
        "mode": "paper_only",
    }
    assert service.actions == [
        ("emergency_close", "manual risk shutdown", "risk-operator"),
    ]


def test_emergency_close_fails_closed_when_service_action_is_unavailable():
    client = TestClient(create_app(
        service=SimpleNamespace(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
    ))
    headers = {**auth(ADMIN_KEY), "X-Operator-ID": "risk-operator"}
    response = client.post(
        "/api/v1/paper/emergency-close",
        headers=headers,
        json={"reason": "manual"},
    )
    assert response.status_code == 503


def test_emergency_close_rejects_invalid_reason():
    client = TestClient(create_app(
        service=FakeService(), api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    headers = {**auth(ADMIN_KEY), "X-Operator-ID": "risk-operator"}
    response = client.post(
        "/api/v1/paper/emergency-close",
        headers=headers,
        json={"reason": ""},
    )
    assert response.status_code == 422
