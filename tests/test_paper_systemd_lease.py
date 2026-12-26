"""生产模拟交易systemd模板必须强制启用账户租约。"""
from pathlib import Path


def test_paper_runtime_and_api_units_require_account_lease():
    for filename in (
        "deploy/systemd/binance-paper-runtime.service",
        "deploy/systemd/binance-paper-api.service",
    ):
        content = Path(filename).read_text(encoding="utf-8")
        assert "Environment=PAPER_REQUIRE_ACCOUNT_LEASE=true" in content
        assert "Environment=PAPER_REQUIRE_LOCAL_SQLITE_FILESYSTEM=true" in content
        assert "StateDirectoryMode=0700" in content
        assert "NoNewPrivileges=true" in content
        assert "ProtectSystem=strict" in content
        assert "ReadWritePaths=/var/lib/binance-ai-trader" in content


def test_paper_api_unit_has_no_optional_shared_group_dependencies():
    content = Path("deploy/systemd/binance-paper-api.service").read_text(encoding="utf-8")
    group_lines = [line for line in content.splitlines() if line.startswith("SupplementaryGroups=")]
    assert group_lines == []
    assert "Environment=FUNDING_RESEARCH_SHARED_GROUP_ACCESS=false" in content
    assert "Environment=PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS=true" not in content
    assert "PAPER_ORDER_DB_PATH=/var/lib/binance-ai-trader/paper_orders.sqlite3" in content
    assert "PAPER_RUNTIME_DB_PATH=" not in content
