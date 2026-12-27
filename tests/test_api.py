"""Paper API is directly usable without API-key authentication."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.api.app import create_app


class FakeService:
    def __init__(self):
        self.account_key = "paper-test"
        self.trading_engine = SimpleNamespace(
            paper_trader=SimpleNamespace(
                get_state=lambda: {"balance": 200.0, "has_open_position": False, "bankrupt": False},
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
        return {"status": "closed", "operator_id": actor, "mode": "paper_only"}


def test_dashboard_reads_require_owner_login(auth_manager, authenticated_client_factory):
    client = authenticated_client_factory(create_app(service=FakeService(), auth_manager=auth_manager))
    assert client.get("/healthz").json() == {"status": "ok", "mode": "paper_only"}
    assert client.get("/api/v1/runtime/status").status_code == 200
    assert client.get("/api/v1/paper/account").status_code == 200
    assert client.get("/api/v1/paper/orders").status_code == 200
    assert client.get("/api/v1/market-data/health").json()["status"] == "healthy"


def test_paper_operator_controls_require_owner_login(auth_manager, authenticated_client_factory):
    service = FakeService()
    client = authenticated_client_factory(create_app(service=service, auth_manager=auth_manager))
    pause = client.post("/api/v1/paper/pause", json={"reason": "test"})
    resume = client.post("/api/v1/paper/resume")
    close = client.post("/api/v1/paper/emergency-close", json={"reason": "test"})
    assert pause.status_code == 200
    assert resume.status_code == 200
    assert close.status_code == 200
    assert [action[0] for action in service.actions] == ["pause", "resume", "emergency_close"]
    assert all(action[-1] == "owner" for action in service.actions)


def test_missing_runtime_reports_unavailable_after_authentication(auth_manager, authenticated_client_factory):
    client = authenticated_client_factory(create_app(auth_manager=auth_manager))
    response = client.get("/api/v1/paper/account")
    assert response.status_code == 503
    assert "PaperTradingService未连接" in response.json()["detail"]


def test_docs_are_disabled_and_untrusted_hosts_are_rejected(auth_manager, authenticated_client_factory):
    client = authenticated_client_factory(create_app(service=FakeService(), auth_manager=auth_manager, allowed_hosts=["localhost", "testserver"]))
    assert client.get("/docs").status_code == 404
    assert client.get("/healthz", headers={"host": "evil.example"}).status_code == 400


def test_rate_limit_blocks_excess_requests_but_keeps_liveness(auth_manager, authenticated_client_factory):
    client = authenticated_client_factory(create_app(service=FakeService(), auth_manager=auth_manager, rate_limit_requests_per_window=1, rate_limit_window_seconds=60))
    first = client.get("/api/v1/market-data/health")
    second = client.get("/api/v1/market-data/health")
    health = client.get("/healthz")
    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert health.status_code == 200
