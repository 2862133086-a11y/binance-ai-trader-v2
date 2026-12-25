"""DeepSeek 备用模型和安全故障切换测试，不调用真实服务。"""
import httpx
import pytest

from backend.ai.kimi_provider import KimiConfig, KimiResearchProvider, MOONSHOT_CHAT_URL

from backend.ai.provider import AIProviderError
from backend.ai.deepseek_provider import (
    DEEPSEEK_CHAT_URL,
    DeepSeekConfig,
    DeepSeekResearchProvider,
)
from backend.ai.router import ResearchProviderChain, build_research_provider


def test_deepseek_uses_fixed_endpoint_and_no_tools():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["payload"] = request.read().decode()
        return httpx.Response(200, json={
            "model": "deepseek-flash",
            "choices": [{"message": {"content": "仅供人工审核的研究结论"}}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 9, "total_tokens": 17},
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = DeepSeekResearchProvider(
        DeepSeekConfig("deepseek-test-key", "deepseek-flash"),
        client=client,
    )
    result = provider.analyze("只分析脱敏证据")
    assert seen["url"] == DEEPSEEK_CHAT_URL
    assert seen["auth"] == "Bearer deepseek-test-key"
    assert '"tools"' not in seen["payload"]
    assert '"stream":false' in seen["payload"]
    assert result["provider"] == "deepseek"
    assert result["usage"]["total_tokens"] == 17
    assert result["research_only"] is True
    assert result["trading_authorized"] is False
    assert result["automatic_strategy_update"] is False
    provider.close()


def test_chain_fails_over_on_transient_failure_only():
    class Primary:
        def analyze(self, prompt):
            raise AIProviderError("temporary", retryable=True)
    class Backup:
        def analyze(self, prompt):
            return {"provider": "deepseek", "text": "backup"}
    result = ResearchProviderChain(Primary(), Backup()).analyze("research")
    assert result["provider"] == "deepseek"
    assert result["failover"]["used"] is True


def test_chain_does_not_fail_over_on_auth_or_configuration_error():
    class Primary:
        def analyze(self, prompt):
            raise AIProviderError("HTTP 401", retryable=False)
    class Backup:
        def analyze(self, prompt):
            pytest.fail("backup must not be called")
    with pytest.raises(AIProviderError):
        ResearchProviderChain(Primary(), Backup()).analyze("research")


def test_factory_is_disabled_by_default():
    assert build_research_provider({}) is None


def test_factory_builds_openai_primary_and_deepseek_backup():
    chain = build_research_provider({
        "AI_ENABLED": "true",
        "AI_PRIMARY_PROVIDER": "openai",
        "AI_FALLBACK_PROVIDER": "deepseek",
        "OPENAI_API_KEY": "openai-test",
        "OPENAI_MODEL": "openai-model",
        "DEEPSEEK_API_KEY": "deepseek-test",
        "DEEPSEEK_MODEL": "deepseek-flash",
    })
    assert isinstance(chain, ResearchProviderChain)
    assert chain.primary._config.model == "openai-model"
    assert chain.backup._config.model == "deepseek-flash"
    chain.close()


def test_factory_rejects_same_primary_and_backup():
    with pytest.raises(AIProviderError, match="不能相同"):
        build_research_provider({
            "AI_ENABLED": "true",
            "AI_PRIMARY_PROVIDER": "deepseek",
            "AI_FALLBACK_PROVIDER": "deepseek",
            "DEEPSEEK_API_KEY": "key",
        })



def test_deepseek_factory_uses_same_bounded_configuration():
    base = {
        "AI_ENABLED": "true",
        "AI_PRIMARY_PROVIDER": "deepseek",
        "DEEPSEEK_API_KEY": "test-key",
    }
    with pytest.raises(AIProviderError, match="AI_TIMEOUT_SECONDS"):
        build_research_provider({**base, "AI_TIMEOUT_SECONDS": "999"})
    with pytest.raises(AIProviderError, match="AI_MAX_OUTPUT_TOKENS"):
        build_research_provider({**base, "AI_MAX_OUTPUT_TOKENS": "0"})
    with pytest.raises(AIProviderError, match="AI_MAX_INPUT_CHARACTERS"):
        build_research_provider({**base, "AI_MAX_INPUT_CHARACTERS": "bad"})



def test_kimi_uses_fixed_endpoint_and_research_only_payload():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["payload"] = request.read().decode()
        return httpx.Response(200, json={
            "model": "kimi-k3.1-pro",
            "choices": [{"message": {"content": "Kimi研究结果"}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = KimiResearchProvider(
        KimiConfig("kimi-test-key", "kimi-k3.1-pro"),
        client=client,
    )
    result = provider.analyze("只分析脱敏证据")
    assert seen["url"] == MOONSHOT_CHAT_URL
    assert seen["auth"] == "Bearer kimi-test-key"
    assert '"tools"' not in seen["payload"]
    assert '"stream":false' in seen["payload"]
    assert result["provider"] == "kimi"
    assert result["usage"]["total_tokens"] == 30
    assert result["research_only"] is True
    assert result["trading_authorized"] is False
    assert result["automatic_strategy_update"] is False
    provider.close()


def test_factory_builds_kimi_provider_with_default_model():
    provider = build_research_provider({
        "AI_ENABLED": "true",
        "AI_PRIMARY_PROVIDER": "kimi",
        "MOONSHOT_API_KEY": "kimi-test-key",
    })
    assert isinstance(provider, KimiResearchProvider)
    assert provider._config.model == "kimi-k3.1-pro"
    provider.close()


def test_kimi_does_not_fail_over_on_auth_error():
    class Primary:
        def analyze(self, prompt):
            raise AIProviderError("HTTP 401", retryable=False)
    class Backup:
        def analyze(self, prompt):
            pytest.fail("backup must not be called")
    with pytest.raises(AIProviderError):
        ResearchProviderChain(Primary(), Backup()).analyze("research")



def test_factory_allows_kimi_as_backup():
    chain = build_research_provider({
        "AI_ENABLED": "true",
        "AI_PRIMARY_PROVIDER": "openai",
        "AI_FALLBACK_PROVIDER": "kimi",
        "OPENAI_API_KEY": "openai-test",
        "OPENAI_MODEL": "openai-model",
        "MOONSHOT_API_KEY": "kimi-test-key",
    })
    assert isinstance(chain, ResearchProviderChain)
    assert chain.primary._config.model == "openai-model"
    assert isinstance(chain.backup, KimiResearchProvider)
    assert chain.backup._config.model == "kimi-k3.1-pro"
    chain.close()



def test_factory_builds_distinct_third_shadow_provider():
    chain = build_research_provider({
        "AI_ENABLED": "true",
        "AI_PRIMARY_PROVIDER": "openai",
        "AI_FALLBACK_PROVIDER": "deepseek",
        "AI_SHADOW_PROVIDER": "kimi",
        "OPENAI_API_KEY": "openai-test",
        "OPENAI_MODEL": "openai-model",
        "DEEPSEEK_API_KEY": "deepseek-test",
        "MOONSHOT_API_KEY": "kimi-test",
    })
    assert isinstance(chain, ResearchProviderChain)
    assert chain.primary._config.model == "openai-model"
    assert chain.backup._config.model == "deepseek-flash"
    assert isinstance(chain.shadow_reviewer_provider, KimiResearchProvider)
    chain.close()


def test_factory_rejects_shadow_provider_duplicating_primary_or_backup():
    base = {
        "AI_ENABLED": "true",
        "AI_PRIMARY_PROVIDER": "openai",
        "AI_FALLBACK_PROVIDER": "deepseek",
        "OPENAI_API_KEY": "openai-test",
        "OPENAI_MODEL": "openai-model",
        "DEEPSEEK_API_KEY": "deepseek-test",
    }
    with pytest.raises(AIProviderError, match="影子审查模型"):
        build_research_provider({**base, "AI_SHADOW_PROVIDER": "openai"})
    with pytest.raises(AIProviderError, match="影子审查模型"):
        build_research_provider({**base, "AI_SHADOW_PROVIDER": "deepseek"})
