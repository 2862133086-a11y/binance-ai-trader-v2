from pathlib import Path


def test_paper_api_caddy_routes_preserve_api_path_and_loopback_only():
    root = Path(__file__).resolve().parents[1]
    snippet = (root / "deploy/caddy/paper-api-routes.caddy").read_text(encoding="utf-8")
    assert "@paper_api path /api /api/*" in snippet
    assert "handle @paper_api {" in snippet
    assert not any(line.strip().startswith("handle_path ") for line in snippet.splitlines())
    assert snippet.count("reverse_proxy 127.0.0.1:8000") == 2
    assert "@paper_health path /healthz" in snippet
    assert "0.0.0.0" not in snippet
    assert "file_server" not in snippet
