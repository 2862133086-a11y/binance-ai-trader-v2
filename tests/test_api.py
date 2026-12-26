"""FastAPI控制面认证、权限和模拟账户路由测试。"""

from types import SimpleNamespace
import time

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app, normalize_key_ring


READ_KEY = "r" * 32
ADMIN_KEY = "a" * 32
OPERATOR_KEY = "o" * 32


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


def test_api_and_admin_key_rings_accept_old_and_new_keys_during_rotation():
    old_read = "p" * 32
    new_admin = "b" * 32
    service = FakeService()
    client = TestClient(create_app(
        service=service,
        api_keys=(READ_KEY, old_read),
        admin_keys=(ADMIN_KEY, new_admin),
    ))

    for key in (READ_KEY, old_read):
        response = client.get("/api/v1/runtime/status", headers=auth(key))
        assert response.status_code == 200

    for index, key in enumerate((ADMIN_KEY, new_admin)):
        response = client.post(
            "/api/v1/paper/pause",
            headers={**auth(key), "X-Operator-ID": f"rotating-admin-{index}"},
            json={"reason": "rotation test"},
        )
        assert response.status_code == 200


def test_key_ring_validation_rejects_duplicates_short_keys_and_cross_role_reuse():
    with pytest.raises(ValueError, match="重复"):
        normalize_key_ring([READ_KEY, READ_KEY], label="PAPER_API_KEYS")
    with pytest.raises(ValueError, match="至少24个字符"):
        normalize_key_ring(["short"], label="PAPER_API_KEYS")
    with pytest.raises(ValueError, match="不同密钥"):
        create_app(api_keys=[READ_KEY], admin_keys=[READ_KEY])
    with pytest.raises(ValueError, match="不能同时设置"):
        create_app(api_key=READ_KEY, api_keys=[READ_KEY], admin_key=ADMIN_KEY)


def test_key_ring_environment_variable_overrides_legacy_key_and_supports_fallback():
    assert normalize_key_ring(
        "new-" + "n" * 24 + ",old-" + "o" * 24,
        "legacy-" + "l" * 24,
        "PAPER_API_KEYS",
    ) == ("new-" + "n" * 24, "old-" + "o" * 24)
    assert normalize_key_ring(
        None, "legacy-" + "l" * 24, "PAPER_API_KEYS"
    ) == ("legacy-" + "l" * 24,)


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
        admin_operator_keys={"risk-operator": OPERATOR_KEY},
    ))
    body = {"reason": "manual risk review"}
    assert client.post(
        "/api/v1/paper/pause", headers=auth(READ_KEY), json=body,
    ).status_code == 401
    pause_headers = auth(OPERATOR_KEY)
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


def test_shared_admin_key_cannot_spoof_operator_identity():
    import pytest

    with pytest.raises(ValueError, match="至少24个字符"):
        create_app(api_key="short")

    client = TestClient(create_app(
        service=FakeService(), api_key=READ_KEY, admin_key=ADMIN_KEY,
    ))
    response = client.post(
        "/api/v1/paper/pause",
        headers={**auth(ADMIN_KEY), "X-Operator-ID": "forged-operator"},
        json={"reason": "pause"},
    )
    assert response.status_code == 200
    assert response.json()["actor"] == "admin"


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
        admin_operator_keys={"risk-operator": OPERATOR_KEY},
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
    ).status_code == 401

    headers = auth(OPERATOR_KEY)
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
        admin_operator_keys={"risk-operator": OPERATOR_KEY},
    ))
    headers = auth(OPERATOR_KEY)
    response = client.post(
        "/api/v1/paper/emergency-close",
        headers=headers,
        json={"reason": "manual"},
    )
    assert response.status_code == 503


def test_emergency_close_rejects_invalid_reason():
    client = TestClient(create_app(
        service=FakeService(), api_key=READ_KEY, admin_key=ADMIN_KEY,
        admin_operator_keys={"risk-operator": OPERATOR_KEY},
    ))
    headers = auth(OPERATOR_KEY)
    response = client.post(
        "/api/v1/paper/emergency-close",
        headers=headers,
        json={"reason": ""},
    )
    assert response.status_code == 422



def test_alert_audit_api_requires_read_and_admin_access_and_tracks_review(tmp_path):
    import pytest
    from backend.market_data.alert_audit_log import SQLiteAlertAuditLog

    audit = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3")
    event = {
        "category": "account_risk",
        "severity": "critical",
        "symbol": "BTCUSDT",
        "message": "paper account risk limit reached",
        "details": {"balance": 180.0},
        "fingerprint": "b" * 64,
    }
    event_id = audit(event)["event_id"]
    client = TestClient(create_app(
        service=FakeService(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
        alert_audit_log=audit,
        operator_keys={"risk-operator": OPERATOR_KEY},
    ))
    path = f"/api/v1/alerts/audit/{event_id}"

    assert client.get("/api/v1/alerts/audit").status_code == 401
    assert client.get(
        "/api/v1/alerts/audit", headers=auth(READ_KEY),
    ).json()["count"] == 1
    assert client.post(
        f"{path}/acknowledge",
        headers=auth(READ_KEY),
        json={"note": "seen"},
    ).status_code == 401
    assert client.post(
        f"{path}/acknowledge",
        headers=auth(ADMIN_KEY),
        json={"note": "seen"},
    ).status_code == 401

    # A caller cannot impersonate an operator by supplying a header with the shared admin key.
    assert client.post(
        f"{path}/acknowledge",
        headers={**auth(ADMIN_KEY), "X-Operator-ID": "risk-operator"},
        json={"note": "spoofed identity"},
    ).status_code == 401
    admin_headers = auth(OPERATOR_KEY)
    acknowledged = client.post(
        f"{path}/acknowledge",
        headers=admin_headers,
        json={"note": "review started"},
    )
    assert acknowledged.status_code == 200
    resolved = client.post(
        f"{path}/resolve",
        headers=admin_headers,
        json={"note": "paper account and order state checked"},
    )
    assert resolved.status_code == 200

    reviews = client.get(
        f"{path}/reviews", headers=auth(READ_KEY),
    )
    assert reviews.status_code == 200
    assert reviews.json()["status"] == "resolved"
    assert reviews.json()["retry_operations"] == []
    assert [row["action"] for row in reviews.json()["reviews"]] == [
        "resolved", "acknowledged",
    ]


def test_alert_audit_api_explicit_retry_is_admin_only_and_preserves_history(tmp_path):
    import pytest
    from backend.market_data.alert_audit_log import SQLiteAlertAuditLog

    calls = []
    def notifier(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise RuntimeError("temporary notification outage")

    audit = SQLiteAlertAuditLog(
        tmp_path / "alerts.sqlite3",
        notifier=notifier,
    )
    event = {
        "category": "paper_order_rejected",
        "severity": "critical",
        "symbol": "BTCUSDT",
        "message": "paper order rejected",
        "details": {"order_id": "paper-order-1"},
        "fingerprint": "c" * 64,
    }
    with pytest.raises(RuntimeError, match="temporary"):
        audit(event)
    failed_id = audit.list_events(delivery_status="failed")[0]["id"]
    client = TestClient(create_app(
        service=FakeService(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
        alert_audit_log=audit,
        operator_keys={"risk-operator": OPERATOR_KEY},
    ))
    path = f"/api/v1/alerts/audit/{failed_id}/retry"
    assert client.post(path, headers=auth(READ_KEY)).status_code == 401
    headers = auth(OPERATOR_KEY)
    response = client.post(path, headers=headers)
    assert response.status_code == 200
    assert response.json()["status"] == "retried"
    assert response.json()["actor"] == "risk-operator"
    assert audit.list_retry_operations(failed_id)[0]["actor"] == "risk-operator"
    rows = audit.list_events()
    assert len(rows) == 2
    assert {row["delivery_status"] for row in rows} == {"failed", "delivered"}


def test_alert_audit_api_fails_closed_when_audit_store_is_missing_or_state_invalid():
    client = TestClient(create_app(
        service=FakeService(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
    ))
    assert client.get(
        "/api/v1/alerts/audit", headers=auth(READ_KEY),
    ).status_code == 503

    from backend.market_data.alert_audit_log import SQLiteAlertAuditLog
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as directory:
        audit = SQLiteAlertAuditLog(Path(directory) / "alerts.sqlite3")
        event_id = audit({
            "category": "account_risk",
            "severity": "critical",
            "message": "risk",
            "fingerprint": "d" * 64,
        })["event_id"]
        configured = TestClient(create_app(
            service=FakeService(),
            api_key=READ_KEY,
            admin_key=ADMIN_KEY,
            alert_audit_log=audit,
            operator_keys={"risk-operator": OPERATOR_KEY},
        ))
        headers = auth(OPERATOR_KEY)
        assert configured.post(
            f"/api/v1/alerts/audit/{event_id}/resolve",
            headers=headers,
            json={"note": "not acknowledged"},
        ).status_code == 409
        assert configured.get(
            "/api/v1/alerts/audit?delivery_status=invalid",
            headers=auth(READ_KEY),
        ).status_code == 422



def test_alert_operator_credentials_are_required_unique_and_distinct():
    import pytest

    with pytest.raises(ValueError, match="至少24个字符"):
        create_app(operator_keys={"risk-operator": "short"})
    with pytest.raises(ValueError, match="不同密钥"):
        create_app(operator_keys={
            "risk-a": OPERATOR_KEY,
            "risk-b": OPERATOR_KEY,
        })
    with pytest.raises(ValueError, match="不能与PAPER_ADMIN_KEY相同"):
        create_app(admin_key=ADMIN_KEY, operator_keys={"risk-operator": ADMIN_KEY})



def test_alert_operator_credentials_are_snapshotted_when_app_is_created():
    operator_keys = {"risk-operator": OPERATOR_KEY}
    client = TestClient(create_app(
        service=FakeService(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
        operator_keys=operator_keys,
    ))

    # Mutating the caller-owned mapping after app creation must not change
    # which credential is bound to the audited operator identity.
    operator_keys.clear()
    operator_keys["attacker"] = "x" * 32

    event_id = 1
    from backend.market_data.alert_audit_log import SQLiteAlertAuditLog
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as directory:
        audit = SQLiteAlertAuditLog(Path(directory) / "alerts.sqlite3")
        actual_event_id = audit({
            "category": "account_risk",
            "severity": "warning",
            "message": "snapshot test",
            "fingerprint": "e" * 64,
        })["event_id"]
        # Recreate with the audit store while keeping the original snapshot.
        operator_keys = {"risk-operator": OPERATOR_KEY}
        client = TestClient(create_app(
            service=FakeService(),
            api_key=READ_KEY,
            admin_key=ADMIN_KEY,
            operator_keys=operator_keys,
            alert_audit_log=audit,
        ))
        operator_keys.clear()
        operator_keys["attacker"] = "x" * 32

        path = f"/api/v1/alerts/audit/{actual_event_id}/acknowledge"
        assert client.post(
            path, headers=auth(OPERATOR_KEY), json={"note": "review"},
        ).status_code == 200
        assert client.post(
            path, headers=auth("x" * 32), json={"note": "spoof"},
        ).status_code == 401
        assert audit.list_reviews(actual_event_id)[0]["actor"] == "risk-operator"



def test_api_rate_limit_returns_429_and_health_check_is_exempt():
    client = TestClient(create_app(
        service=FakeService(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
        rate_limit_requests_per_window=2,
        rate_limit_window_seconds=60,
    ))
    headers = auth(READ_KEY)
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/v1/runtime/status", headers=headers).status_code == 200
    assert client.get("/api/v1/runtime/status", headers=headers).status_code == 200
    limited = client.get("/api/v1/runtime/status", headers=headers)
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1
    assert client.get("/healthz").status_code == 200


def test_api_rate_limit_separates_valid_credentials_behind_same_proxy():
    client = TestClient(create_app(
        service=FakeService(),
        api_keys=("r" * 32, "s" * 32),
        admin_key=ADMIN_KEY,
        rate_limit_requests_per_window=1,
        rate_limit_window_seconds=60,
    ))
    path = "/api/v1/runtime/status"
    assert client.get(path, headers=auth("r" * 32)).status_code == 200
    assert client.get(path, headers=auth("s" * 32)).status_code == 200
    assert client.get(path, headers=auth("r" * 32)).status_code == 429


def test_invalid_credentials_share_peer_rate_limit_bucket():
    client = TestClient(create_app(
        service=FakeService(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
        rate_limit_requests_per_window=1,
        rate_limit_window_seconds=60,
    ))
    path = "/api/v1/runtime/status"
    assert client.get(path, headers=auth("invalid-one")).status_code == 401
    assert client.get(path, headers=auth("invalid-two")).status_code == 429


def test_api_rate_limit_configuration_rejects_unsafe_values():
    with pytest.raises(ValueError, match="每窗口请求上限"):
        create_app(rate_limit_requests_per_window=0)
    with pytest.raises(ValueError, match="限流窗口"):
        create_app(rate_limit_window_seconds=0)
    with pytest.raises(ValueError, match="客户端缓存上限"):
        create_app(rate_limit_max_clients=0)



def test_alert_operator_auth_compares_every_configured_key(monkeypatch):
    import backend.api.app as api_module

    operator_keys = {
        "risk-a": "x" * 32,
        "risk-b": "y" * 32,
        "risk-c": "z" * 32,
    }
    client = TestClient(create_app(
        service=FakeService(),
        api_key=READ_KEY,
        admin_key=ADMIN_KEY,
        operator_keys=operator_keys,
    ))
    original_compare = api_module.hmac.compare_digest
    compared = []

    def counting_compare(left, right):
        compared.append((left, right))
        return original_compare(left, right)

    monkeypatch.setattr(api_module.hmac, "compare_digest", counting_compare)
    response = client.post(
        "/api/v1/alerts/audit/1/acknowledge",
        headers=auth(operator_keys["risk-a"]),
        json={"note": "timing test"},
    )
    assert response.status_code == 503
    # The middleware first compares the bearer against every configured
    # credential to select a bounded rate-limit bucket. The endpoint then
    # compares it against every alert-operator credential to bind identity.
    assert [right for _, right in compared] == [
        READ_KEY, ADMIN_KEY, *operator_keys.values(), *operator_keys.values(),
    ]


def test_alert_operator_key_mapping_has_a_hard_size_limit():
    with pytest.raises(ValueError, match="1到100个"):
        create_app(operator_keys={
            f"operator-{index}": f"{index:032d}"
            for index in range(101)
        })



def test_normalize_operator_keys_parses_json_and_rejects_invalid_mapping():
    from backend.api.app import normalize_operator_keys

    assert normalize_operator_keys(
        '{"risk-a":"x-xxxxxxxxxxxxxxxxxxxxxxxx",'
        '"risk-b":"y-yyyyyyyyyyyyyyyyyyyyyyyy"}'
    ) == {
        "risk-a": "x-xxxxxxxxxxxxxxxxxxxxxxxx",
        "risk-b": "y-yyyyyyyyyyyyyyyyyyyyyyyy",
    }
    assert normalize_operator_keys(None) is None
    with pytest.raises(ValueError, match="JSON对象"):
        normalize_operator_keys("{bad json")
    with pytest.raises(ValueError, match="重复操作员ID"):
        normalize_operator_keys(
            '{"risk-a":"x-xxxxxxxxxxxxxxxxxxxxxxxx",'
            '"risk-a":"y-yyyyyyyyyyyyyyyyyyyyyyyy"}'
        )
    with pytest.raises(ValueError, match="无效操作员ID"):
        normalize_operator_keys({"invalid id": "x" * 32})
    with pytest.raises(ValueError, match="至少24个字符"):
        normalize_operator_keys({"risk-a": "short"})
    with pytest.raises(ValueError, match="不同密钥"):
        normalize_operator_keys({"risk-a": "x" * 32, "risk-b": "x" * 32})


def test_admin_operator_credentials_are_distinct_from_other_roles():
    with pytest.raises(ValueError, match="只读API密钥复用"):
        create_app(
            api_keys=[READ_KEY], admin_keys=[ADMIN_KEY],
            admin_operator_keys={"risk-operator": READ_KEY},
        )
    with pytest.raises(ValueError, match="共享管理员密钥复用"):
        create_app(
            api_keys=[READ_KEY], admin_keys=[ADMIN_KEY],
            admin_operator_keys={"risk-operator": ADMIN_KEY},
        )
    with pytest.raises(ValueError, match="告警操作员密钥复用"):
        create_app(
            api_keys=[READ_KEY], admin_keys=[ADMIN_KEY],
            operator_keys={"alert-operator": OPERATOR_KEY},
            admin_operator_keys={"risk-operator": OPERATOR_KEY},
        )


def test_admin_operator_key_maps_authenticated_identity_without_header():
    service = FakeService()
    client = TestClient(create_app(
        service=service,
        api_keys=[READ_KEY],
        admin_keys=[ADMIN_KEY],
        admin_operator_keys={"risk-operator": OPERATOR_KEY},
    ))
    response = client.post(
        "/api/v1/paper/pause",
        headers=auth(OPERATOR_KEY),
        json={"reason": "manual risk review"},
    )
    assert response.status_code == 200
    assert response.json()["actor"] == "risk-operator"


def test_identity_bound_admin_operator_keys_can_replace_shared_admin_ring():
    service = FakeService()
    client = TestClient(create_app(
        service=service,
        api_keys=[READ_KEY],
        admin_operator_keys={"risk-operator": OPERATOR_KEY},
    ))
    response = client.post(
        "/api/v1/paper/pause",
        headers=auth(OPERATOR_KEY),
        json={"reason": "operator-bound access"},
    )
    assert response.status_code == 200
    assert response.json()["actor"] == "risk-operator"
    assert client.post(
        "/api/v1/paper/pause",
        headers=auth(ADMIN_KEY),
        json={"reason": "old shared key"},
    ).status_code == 401


class FakeResearchQueue:
    def __init__(self):
        self.calls = []

    def list_jobs(self, *, status=None, limit=100):
        self.calls.append(("list", status, limit))
        return [{"job_id": "f" * 32, "status": "proposed"}]

    def approve_for_backtest(self, job_id, **kwargs):
        self.calls.append(("approve", job_id, kwargs))
        return {"job_id": job_id, "status": "approved", "approved_by": kwargs["approved_by"]}

    def reject(self, job_id, *, rejected_by, reason):
        self.calls.append(("reject", job_id, rejected_by, reason))
        return {"job_id": job_id, "status": "rejected", "rejected_by": rejected_by}


def test_research_approval_routes_require_named_human_admin_and_ignore_claimed_actor():
    queue = FakeResearchQueue()
    registry = object()
    dataset_store = object()
    client = TestClient(create_app(
        api_keys=[READ_KEY],
        admin_keys=[ADMIN_KEY],
        admin_operator_keys={"research-reviewer": OPERATOR_KEY},
        research_queue=queue,
        strategy_registry=registry,
        research_dataset_store=dataset_store,
    ))

    assert client.get(
        "/api/v1/research/jobs", headers=auth(READ_KEY),
    ).status_code == 401
    assert client.get(
        "/api/v1/research/jobs", headers=auth(ADMIN_KEY),
    ).status_code == 401

    listed = client.get(
        "/api/v1/research/jobs?status=proposed&limit=5",
        headers=auth(OPERATOR_KEY),
    )
    assert listed.status_code == 200
    assert listed.json()["count"] == 1
    oversized_list = client.get(
        "/api/v1/research/jobs?limit=21",
        headers=auth(OPERATOR_KEY),
    )
    assert oversized_list.status_code == 400

    approval = client.post(
        f"/api/v1/research/jobs/{'f' * 32}/approve",
        headers=auth(OPERATOR_KEY),
        json={
            "strategy_id": "trend",
            "candidate_version": 2,
            "dataset_sha256": "a" * 64,
            "price_market": "spot",
            "approval_note": "人工检查证据后批准",
            "approved_by": "forged-ai-actor",
        },
    )
    assert approval.status_code == 200
    assert approval.json()["approved_by"] == "research-reviewer"
    approve_call = next(item for item in queue.calls if item[0] == "approve")
    assert approve_call[2]["approved_by"] == "research-reviewer"
    assert approve_call[2]["strategy_registry"] is registry
    assert approve_call[2]["dataset_store"] is dataset_store

    invalid_boolean_version = client.post(
        f"/api/v1/research/jobs/{'f' * 32}/approve",
        headers=auth(OPERATOR_KEY),
        json={
            "strategy_id": "trend",
            "candidate_version": True,
            "dataset_sha256": "a" * 64,
            "price_market": "spot",
            "approval_note": "boolean versions must be rejected",
        },
    )
    assert invalid_boolean_version.status_code == 422
    assert len([item for item in queue.calls if item[0] == "approve"]) == 1

    rejected = client.post(
        f"/api/v1/research/jobs/{'f' * 32}/reject",
        headers=auth(OPERATOR_KEY),
        json={"reason": "样本不足", "rejected_by": "forged-ai-actor"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["rejected_by"] == "research-reviewer"


def test_research_approval_fails_closed_without_named_operator_credentials():
    queue = FakeResearchQueue()
    shared_admin_client = TestClient(create_app(
        api_keys=[READ_KEY],
        admin_keys=[ADMIN_KEY],
        research_queue=queue,
    ))
    response = shared_admin_client.get(
        "/api/v1/research/jobs", headers=auth(ADMIN_KEY),
    )
    assert response.status_code == 503
    assert "具名研究审批管理员凭据未配置" in response.json()["detail"]

    missing_queue = TestClient(create_app(
        api_keys=[READ_KEY],
        admin_operator_keys={"research-reviewer": OPERATOR_KEY},
    ))
    response = missing_queue.get(
        "/api/v1/research/jobs", headers=auth(OPERATOR_KEY),
    )
    assert response.status_code == 503



def test_admin_api_exposes_read_only_unified_ledger_reconciliation(tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore
    from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger

    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    orders = PaperOrderStateStore(tmp_path / "paper-orders.sqlite3")
    orders.save_account_snapshot(
        "paper-main", {"balance": 200.0, "position": None, "history": []},
        expected_version=0,
    )
    client = TestClient(create_app(
        admin_key=ADMIN_KEY,
        unified_portfolio_ledger=ledger,
        paper_order_state_store=orders,
    ))

    assert client.get("/api/v1/paper/ledger/reconciliation").status_code == 401
    response = client.get(
        "/api/v1/paper/ledger/reconciliation", headers=auth(ADMIN_KEY),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "reconciliation_required"
    assert body["new_entries_allowed"] is False
    assert body["atomic_strategy_position_integration"] is False
    assert body["read_only"] is True
    assert body["paper_only"] is True


def test_admin_api_fails_closed_when_reconciliation_dependencies_are_missing():
    client = TestClient(create_app(admin_key=ADMIN_KEY))
    response = client.get(
        "/api/v1/paper/ledger/reconciliation", headers=auth(ADMIN_KEY),
    )
    assert response.status_code == 503



def test_runtime_status_is_available_without_a_trading_service():
    client = TestClient(create_app(
        service=None,
        runtime_status_provider=lambda: {
            "status": "disconnected",
            "mode": "paper_only",
            "runtime_connected": False,
            "reason": "runtime_not_started",
        },
        api_keys=[READ_KEY],
        admin_keys=[ADMIN_KEY],
    ))

    status = client.get("/api/v1/runtime/status", headers=auth(READ_KEY))
    assert status.status_code == 200
    assert status.json()["status"] == "disconnected"
    assert status.json()["runtime_connected"] is False
    assert client.get("/api/v1/runtime/status").status_code == 401
    assert client.get(
        "/api/v1/paper/account", headers=auth(READ_KEY),
    ).status_code == 503


def test_runtime_status_without_provider_reports_disconnected_when_service_missing():
    client = TestClient(create_app(
        service=None,
        api_keys=[READ_KEY],
        admin_keys=[ADMIN_KEY],
    ))
    response = client.get("/api/v1/runtime/status", headers=auth(READ_KEY))
    assert response.status_code == 200
    assert response.json()["status"] == "disconnected"
    assert response.json()["runtime_connected"] is False
