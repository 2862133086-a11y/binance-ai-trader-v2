"""Paper API read-only access and fail-closed operator route tests."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.api.app import create_app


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


def test_health_and_read_only_dashboard_do_not_require_api_keys():
    service = FakeService()
    client = TestClient(create_app(
        service=service,
        runtime_status_provider=lambda: {"status": "running", "mode": "paper_only"},
    ))
    assert client.get("/healthz").json() == {"status": "ok", "mode": "paper_only"}
    assert client.get("/api/v1/runtime/status").json()["status"] == "running"
    assert client.get("/api/v1/market-data/health").json()["status"] == "healthy"
    account = client.get("/api/v1/paper/account")
    assert account.status_code == 200
    assert account.json()["balance"] == 200.0
    orders = client.get("/api/v1/paper/orders")
    assert orders.status_code == 200
    assert orders.json()["orders"][0]["order_id"] == "paper-order-1"


def test_operator_mutations_fail_closed_without_identity_mechanism():
    service = FakeService()
    client = TestClient(create_app(service=service))
    for path, body in (
        ("/api/v1/paper/pause", {"reason": "test"}),
        ("/api/v1/paper/resume", None),
        ("/api/v1/paper/emergency-close", {"reason": "test"}),
    ):
        response = client.post(path, json=body) if body is not None else client.post(path)
        assert response.status_code == 503
    assert service.actions == []


def test_alert_and_research_operator_routes_fail_closed():
    client = TestClient(create_app())
    alert = client.get("/api/v1/alerts/audit")
    assert alert.status_code in {404, 503}
    research = client.get("/api/v1/research/jobs")
    assert research.status_code == 503


def test_missing_paper_service_still_fails_closed_for_business_data():
    client = TestClient(create_app())
    assert client.get("/api/v1/paper/account").status_code == 503


def test_docs_are_disabled_and_untrusted_hosts_are_rejected():
    client = TestClient(create_app(
        service=FakeService(),
        allowed_hosts=["localhost", "testserver"],
    ))
    assert client.get("/docs").status_code == 404
    assert client.get("/healthz", headers={"host": "evil.example"}).status_code == 400


def test_rate_limit_blocks_excess_requests_but_keeps_liveness():
    client = TestClient(create_app(
        rate_limit_requests_per_window=1,
        rate_limit_window_seconds=60,
    ))
    first = client.get("/api/v1/runtime/status")
    second = client.get("/api/v1/runtime/status")
    health = client.get("/healthz")
    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert health.status_code == 200
