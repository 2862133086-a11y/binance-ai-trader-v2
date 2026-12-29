from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_console_api_requests_use_site_root_not_static_asset_base():
    source = (ROOT / "frontend/src/App.jsx").read_text(encoding="utf-8")
    assert "new URL(path, window.location.origin)" in source
    assert "import.meta.env.BASE_URL" not in source
    assert "${API_BASE}${path}" not in source


def test_paper_api_systemd_template_loads_required_owner_auth_environment():
    source = (ROOT / "deploy/systemd/binance-paper-api.service").read_text(encoding="utf-8")
    assert "EnvironmentFile=/etc/binance-ai-trader/paper-runtime.env" in source
    assert "EnvironmentFile=/etc/binance-ai-trader/auth.env" in source
    assert "EnvironmentFile=-/etc/binance-ai-trader/auth.env" not in source
