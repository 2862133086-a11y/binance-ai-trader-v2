"""Paper API public-read and fail-closed private route tests."""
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


def test_health_and_public_market_health_do_not_require_api_keys():
    client = TestClient(create_app(service=FakeService()))
    assert client.get("/healthz").json() == {"status": "ok", "mode": "paper_only"}
    market_health = client.get("/api/v1/market-data/health")
    assert market_health.status_code == 200
    assert market_health.json()["status"] == "healthy"


def test_private_paper_account_and_audit_reads_fail_closed_without_identity():
    client = TestClient(create_app(service=FakeService()))
    private_paths = (
        "/api/v1/runtime/status",
        "/api/v1/paper/account",
        "/api/v1/paper/orders",
        "/api/v1/paper/review",
        "/api/v1/paper/ledger/reconciliation",
        "/api/v1/funding-arbitrage/opportunities",
        "/api/v1/alerts/audit",
        "/api/v1/alerts/audit/1/reviews",
        "/api/v1/research/jobs",
    )
    for path in private_paths:
        response = client.get(path)
        assert response.status_code == 503, (path, response.status_code)


def test_operator_mutations_fail_closed_without_identity_mechanism():
    service = FakeService()
    client = TestClient(create_app(service=service))
    for path, body in (
        ("/api/v1/paper/pause", {"reason": "test"}),
        ("/api/v1/paper/resume", None),
        ("/api/v1/paper/emergency-close", {"reason": "test"}),
        ("/api/v1/alerts/audit/1/acknowledge", {"note": "test"}),
        ("/api/v1/alerts/audit/1/resolve", {"note": "test"}),
        ("/api/v1/alerts/audit/1/retry", None),
        ("/api/v1/research/jobs/job-1/approve", {
            "strategy_id": "trend",
            "candidate_version": 1,
            "dataset_sha256": "0" * 64,
            "price_market": "perpetual",
            "approval_note": "test",
        }),
        ("/api/v1/research/jobs/job-1/reject", {"reason": "test"}),
    ):
        response = client.post(path, json=body) if body is not None else client.post(path)
        assert response.status_code == 503, (path, response.status_code)
    assert service.actions == []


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
        service=FakeService(),
        rate_limit_requests_per_window=1,
        rate_limit_window_seconds=60,
    ))
    first = client.get("/api/v1/market-data/health")
    second = client.get("/api/v1/market-data/health")
    health = client.get("/healthz")
    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert health.status_code == 200
