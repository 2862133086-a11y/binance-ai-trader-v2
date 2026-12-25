"""AI 研究模型选择与受限故障切换。"""
from __future__ import annotations

import os
from typing import Any


from backend.ai.provider import (
    AIProviderError,
    OpenAIConfig,
    OpenAIResearchProvider,
)
from backend.ai.deepseek_provider import DeepSeekConfig, DeepSeekResearchProvider
from backend.ai.kimi_provider import KimiConfig, KimiResearchProvider


class ResearchProviderChain:
    """主模型遇到可恢复网络/限流/服务端错误时切换备用模型。

    不对鉴权、配置、内容或请求错误切换，避免掩盖配置问题和重复计费。
    """

    def __init__(self, primary: Any, backup: Any = None):
        self.primary = primary
        self.backup = backup

    def analyze(self, prompt: str) -> dict:
        try:
            return self.primary.analyze(prompt)
        except AIProviderError as error:
            if self.backup is None or not error.retryable:
                raise
            result = self.backup.analyze(prompt)
            result["failover"] = {
                "used": True,
                "reason": "primary_transient_failure",
                "primary_error": str(error),
            }
            return result

    def close(self):
        seen = set()
        for provider in (self.primary, self.backup, getattr(self, "shadow_reviewer_provider", None)):
            if provider is not None and id(provider) not in seen:
                seen.add(id(provider))
                close = getattr(provider, "close", None)
                if callable(close):
                    close()


def build_research_provider(environ=None, *, client_factory=None):
    """按环境变量创建模型链；默认禁用，不执行网络请求。"""
    env = os.environ if environ is None else environ
    enabled = str(env.get("AI_ENABLED", "false")).strip().lower()
    if enabled not in {"1", "true", "yes"}:
        return None

    primary_name = str(
        env.get("AI_PRIMARY_PROVIDER", env.get("AI_PROVIDER", "disabled"))
    ).strip().lower()
    backup_name = str(env.get("AI_FALLBACK_PROVIDER", "")).strip().lower()
    shadow_name = str(env.get("AI_SHADOW_PROVIDER", "")).strip().lower()

    def bounded(name, default, minimum, maximum, cast=float):
        try:
            value = cast(env.get(name, default))
        except (TypeError, ValueError):
            raise AIProviderError(f"{name}配置无效") from None
        if not minimum <= value <= maximum:
            raise AIProviderError(f"{name}超出允许范围")
        return value

    timeout = bounded("AI_TIMEOUT_SECONDS", 20, 1, 60)
    output_tokens = bounded("AI_MAX_OUTPUT_TOKENS", 1200, 1, 4000, int)
    input_chars = bounded("AI_MAX_INPUT_CHARACTERS", 20000, 1, 100000, int)

    def make(name):
        if name == "openai":
            key = str(env.get("OPENAI_API_KEY", "")).strip()
            model = str(env.get("OPENAI_MODEL", "")).strip()
            if not key or not model:
                raise AIProviderError("OpenAI主/备模型已配置但缺少API Key或模型名")
            config = OpenAIConfig(
                api_key=key,
                model=model,
                timeout_seconds=timeout,
                max_output_tokens=output_tokens,
                max_input_characters=input_chars,
            )
            client = client_factory() if client_factory else None
            return OpenAIResearchProvider(config, client=client)
        if name == "deepseek":
            key = str(env.get("DEEPSEEK_API_KEY", "")).strip()
            model = str(env.get("DEEPSEEK_MODEL", "deepseek-flash")).strip()
            if not key or not model:
                raise AIProviderError("DeepSeek主/备模型已配置但缺少API Key或模型名")
            config = DeepSeekConfig(
                api_key=key,
                model=model,
                timeout_seconds=timeout,
                max_output_tokens=output_tokens,
                max_input_characters=input_chars,
            )
            client = client_factory() if client_factory else None
            return DeepSeekResearchProvider(config, client=client)
        if name == "kimi":
            key = str(env.get("MOONSHOT_API_KEY", "")).strip()
            model = str(env.get("MOONSHOT_MODEL", "kimi-k3.1-pro")).strip()
            if not key or not model:
                raise AIProviderError("Kimi主/备模型已配置但缺少MOONSHOT_API_KEY或模型名")
            config = KimiConfig(
                api_key=key,
                model=model,
                timeout_seconds=timeout,
                max_output_tokens=output_tokens,
                max_input_characters=input_chars,
            )
            client = client_factory() if client_factory else None
            return KimiResearchProvider(config, client=client)
        raise AIProviderError(f"不支持的AI供应商配置: {name}")

    if primary_name not in {"openai", "deepseek", "kimi"}:
        raise AIProviderError("AI已启用，但AI_PRIMARY_PROVIDER必须为openai、deepseek或kimi")
    if backup_name and backup_name not in {"openai", "deepseek", "kimi"}:
        raise AIProviderError("AI_FALLBACK_PROVIDER必须为openai、deepseek或kimi")
    if backup_name == primary_name:
        raise AIProviderError("AI主模型和备用模型不能相同")
    if shadow_name and shadow_name not in {"openai", "deepseek", "kimi"}:
        raise AIProviderError("AI_SHADOW_PROVIDER必须为openai、deepseek或kimi")
    if shadow_name and shadow_name in {primary_name, backup_name}:
        raise AIProviderError("影子审查模型必须与主模型和备用模型不同")

    primary = make(primary_name)
    backup = None
    shadow = None
    try:
        backup = make(backup_name) if backup_name else None
        shadow = make(shadow_name) if shadow_name else None
    except Exception:
        for item in (primary, backup, shadow):
            if item is not None:
                item.close()
        raise
    if backup is None and shadow is None:
        return primary
    chain = ResearchProviderChain(primary, backup)
    chain.shadow_reviewer_provider = shadow
    return chain
