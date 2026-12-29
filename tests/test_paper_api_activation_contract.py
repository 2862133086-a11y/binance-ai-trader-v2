from __future__ import annotations

import urllib.error

from deploy import binance_paper_api_activate as activation


def test_unit_contract_requires_release_working_directory_and_existing_runtime_files(monkeypatch):
    properties = {
        "WorkingDirectory": str(activation.RELEASE_ROOT / "current"),
        "User": "binance-trader",
        "Group": "binance-trader",
        "ExecStart": "/opt/binance-ai-trader-v2/.venv/bin/python -m backend.api.server",
        "EnvironmentFiles": "/etc/binance-ai-trader/paper-runtime.env /etc/binance-ai-trader/auth.env",
    }
    monkeypatch.setattr(activation, "_systemd_property", lambda name: properties[name])
    assert activation._unit_contract_valid()
    properties["WorkingDirectory"] = "/opt/binance-ai-trader-v2"
    assert not activation._unit_contract_valid()


def test_unit_contract_rejects_missing_auth_environment_file(monkeypatch):
    properties = {
        "WorkingDirectory": str(activation.RELEASE_ROOT / "current"),
        "User": "binance-trader",
        "Group": "binance-trader",
        "ExecStart": "/opt/binance-ai-trader-v2/.venv/bin/python -m backend.api.server",
        "EnvironmentFiles": "/etc/binance-ai-trader/paper-runtime.env",
    }
    monkeypatch.setattr(activation, "_systemd_property", lambda name: properties[name])
    assert not activation._unit_contract_valid()


class _Response:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.payload[:limit]


def test_auth_contract_requires_session_and_origin_content_type_rejections(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request.full_url, timeout))
        if request.full_url.endswith("/api/v1/auth/session"):
            return _Response(b'{"authenticated":false}')
        if request.get_header("Origin") == "https://invalid.example":
            raise urllib.error.HTTPError(request.full_url, 403, "forbidden", {}, None)
        if request.get_header("Content-Type") == "text/plain":
            raise urllib.error.HTTPError(request.full_url, 415, "unsupported", {}, None)
        return _Response(b"{}")

    monkeypatch.setattr(activation.urllib.request, "urlopen", fake_urlopen)
    assert activation._auth_contract_valid()
    assert len(calls) == 3


def test_auth_contract_fails_closed_if_owner_auth_session_is_missing(monkeypatch):
    monkeypatch.setattr(
        activation.urllib.request,
        "urlopen",
        lambda request, timeout: _Response(b'{"detail":"not found"}'),
    )
    assert not activation._auth_contract_valid()


def test_legacy_baseline_rollback_requires_paper_health_but_not_new_auth_routes(monkeypatch):
    monkeypatch.setattr(activation, "_systemctl", lambda *args: True)
    monkeypatch.setattr(
        activation.urllib.request,
        "urlopen",
        lambda request, timeout: _Response(b'{"status":"ok","mode":"paper_only"}'),
    )
    monkeypatch.setattr(activation, "_auth_contract_valid", lambda: False)
    assert activation._restart_and_check("legacy-baseline", require_auth=False)
    assert not activation._restart_and_check("new-release", require_auth=True)
