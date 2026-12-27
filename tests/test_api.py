"""Paper API behavior and same-origin write protection."""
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


def test_dashboard_reads_work_without_api_keys():
    client = TestClient(create_app(service=FakeService()))
    assert client.get("/healthz").json() == {"status": "ok", "mode": "paper_only"}
    assert client.get("/api/v1/runtime/status").status_code == 200
    assert client.get("/api/v1/paper/account").status_code == 200
    assert client.get("/api/v1/paper/orders").status_code == 200
    assert client.get("/api/v1/market-data/health").json()["status"] == "healthy"


def test_paper_operator_controls_work_without_api_keys():
    service = FakeService()
    client = TestClient(create_app(service=service))
    pause = client.post("/api/v1/paper/pause", json={"reason": "test"})
    resume = client.post("/api/v1/paper/resume")
    close = client.post("/api/v1/paper/emergency-close", json={"reason": "test"})
    assert pause.status_code == 200
    assert resume.status_code == 200
    assert close.status_code == 200
    assert [action[0] for action in service.actions] == ["pause", "resume", "emergency_close"]
    assert all(action[-1] == "owner" for action in service.actions)


def test_missing_runtime_reports_unavailable_not_authentication_error():
    client = TestClient(create_app())
    response = client.get("/api/v1/paper/account")
    assert response.status_code == 503
    assert "PaperTradingService未连接" in response.json()["detail"]


def test_docs_are_disabled_and_untrusted_hosts_are_rejected():
    client = TestClient(create_app(service=FakeService(), allowed_hosts=["localhost", "testserver"]))
    assert client.get("/docs").status_code == 404
    assert client.get("/healthz", headers={"host": "evil.example"}).status_code == 400


def test_rate_limit_blocks_excess_requests_but_keeps_liveness():
    client = TestClient(create_app(service=FakeService(), rate_limit_requests_per_window=1, rate_limit_window_seconds=60))
    first = client.get("/api/v1/market-data/health")
    second = client.get("/api/v1/market-data/health")
    health = client.get("/healthz")
    assert first.status_code == 200
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert health.status_code == 200


def test_write_requests_require_exact_same_origin_when_guard_enabled():
    service = FakeService()
    client = TestClient(create_app(
        service=service,
        write_allowed_origin="https://paperharbor.duckdns.org",
    ))

    missing_origin = client.post("/api/v1/paper/pause", json={"reason": "test"})
    cross_origin = client.post(
        "/api/v1/paper/pause",
        json={"reason": "test"},
        headers={"Origin": "https://attacker.example"},
    )
    cross_site_metadata = client.post(
        "/api/v1/paper/pause",
        json={"reason": "test"},
        headers={
            "Origin": "https://paperharbor.duckdns.org",
            "Sec-Fetch-Site": "cross-site",
        },
    )
    form_submission = client.post(
        "/api/v1/paper/pause",
        data={"reason": "test"},
        headers={"Origin": "https://paperharbor.duckdns.org"},
    )

    assert missing_origin.status_code == 403
    assert cross_origin.status_code == 403
    assert cross_site_metadata.status_code == 403
    missing_content_type = client.post(
        "/api/v1/paper/pause",
        content='{"reason":"test"}',
        headers={"Origin": "https://paperharbor.duckdns.org"},
    )

    assert missing_origin.status_code == 403
    assert cross_origin.status_code == 403
    assert cross_site_metadata.status_code == 403
    assert form_submission.status_code == 415
    assert missing_content_type.status_code == 415
    assert service.actions == []


def test_same_origin_json_write_requests_are_allowed():
    service = FakeService()
    client = TestClient(create_app(
        service=service,
        write_allowed_origin="https://paperharbor.duckdns.org",
    ))

    response = client.post(
        "/api/v1/paper/pause",
        json={"reason": "same-origin test"},
        headers={
            "Origin": "https://paperharbor.duckdns.org",
            "Sec-Fetch-Site": "same-origin",
        },
    )

    assert response.status_code == 200
    assert service.actions == [("pause", "same-origin test", "owner")]
