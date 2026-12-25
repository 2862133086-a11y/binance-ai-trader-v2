"""AI模型接入层测试：只验证请求边界，不访问真实模型。"""
import httpx
import pytest

from backend.ai.provider import (
    AIProviderError,
    OPENAI_RESPONSES_URL,
    OpenAIConfig,
    OpenAIResearchProvider,
)


def config(**overrides):
    values = {
        "api_key": "test-secret-key",
        "model": "test-model",
        "timeout_seconds": 3,
        "max_output_tokens": 100,
        "max_input_characters": 1000,
    }
    values.update(overrides)
    return OpenAIConfig(**values)


def test_provider_is_disabled_by_default():
    assert OpenAIConfig.from_env({}) is None
    assert OpenAIResearchProvider.from_env(client=object()) is None


def test_enabled_provider_requires_key_and_model():
    with pytest.raises(AIProviderError, match="未配置"):
        OpenAIConfig.from_env({
            "AI_PROVIDER": "openai",
            "AI_ENABLED": "true",
            "OPENAI_API_KEY": "",
            "OPENAI_MODEL": "model",
        })


def test_provider_sends_research_only_request_without_tools():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers["Authorization"]
        seen["payload"] = request.read().decode()
        return httpx.Response(200, json={
            "output_text": "这是研究假设，不是交易指令。",
            "usage": {"input_tokens": 10, "output_tokens": 12, "total_tokens": 22},
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAIResearchProvider(config(), client=client)
    result = provider.analyze("仅分析给定的模拟交易证据。")

    assert seen["url"] == OPENAI_RESPONSES_URL
    assert seen["authorization"] == "Bearer test-secret-key"
    assert '"store":false' in seen["payload"]
    assert '"tools"' not in seen["payload"]
    assert result["text"] == "这是研究假设，不是交易指令。"
    assert result["usage"]["total_tokens"] == 22
    assert result["research_only"] is True
    assert result["trading_authorized"] is False
    assert result["automatic_strategy_update"] is False
    provider.close()


def test_provider_rejects_empty_and_oversized_prompts():
    provider = OpenAIResearchProvider(config(max_input_characters=5))
    with pytest.raises(ValueError, match="非空"):
        provider.analyze(" ")
    with pytest.raises(ValueError, match="超过"):
        provider.analyze("too long")
    provider.close()


def test_provider_hides_http_error_body():
    def handler(request):
        return httpx.Response(401, text="secret should not be echoed")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAIResearchProvider(config(), client=client)
    with pytest.raises(AIProviderError, match="HTTP 401") as error:
        provider.analyze("test")
    assert "secret should not be echoed" not in str(error.value)
    provider.close()


def test_environment_limits_are_bounded():
    with pytest.raises(AIProviderError, match="超出允许范围"):
        OpenAIConfig.from_env({
            "AI_PROVIDER": "openai",
            "AI_ENABLED": "true",
            "OPENAI_API_KEY": "secret",
            "OPENAI_MODEL": "model",
            "AI_TIMEOUT_SECONDS": "500",
        })
