"""AI研究worker必须保持独立身份、资源上限和systemd沙箱。"""
from pathlib import Path


def test_ai_research_worker_isolated_and_resource_bounded():
    content = Path("deploy/systemd/binance-ai-research.service").read_text(
        encoding="utf-8"
    )
    assert "User=binance-ai-research" in content
    assert "Group=binance-ai-research" in content
    assert "EnvironmentFile=/etc/binance-ai-trader/ai-research.env" in content
    assert "StateDirectoryMode=0700" in content
    assert "UMask=0077" in content
    assert "MemoryMax=768M" in content
    assert "CPUQuota=50%" in content
    assert "RuntimeMaxSec=180" in content
    assert "NoNewPrivileges=true" in content
    assert "PrivateDevices=true" in content
    assert "ProtectSystem=strict" in content
    assert "ProtectHome=true" in content
    assert "CapabilityBoundingSet=" in content
    assert "ReadWritePaths=/var/lib/binance-ai-research" in content
    assert "OPENAI_API_KEY=" not in content
    assert "DEEPSEEK_API_KEY=" not in content
    assert "MOONSHOT_API_KEY=" not in content
