"""受限 OpenAI Responses API 适配器。

该模块仅提供研究文本生成，不暴露工具调用、函数调用或交易执行能力。
默认关闭；调用者必须显式启用并提供 API 凭据与模型名称。
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import time
from typing import Any

import httpx


OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"
RESEARCH_ONLY_INSTRUCTIONS = (
    "You are a research assistant for a paper-trading system. "
    "Analyze only the supplied evidence. Clearly distinguish facts, "
    "hypotheses, and uncertainty. Do not claim to have accessed live markets. "
    "Never request credentials. Never issue, authorize, or simulate exchange "
    "orders. Never change strategies or risk limits. Return recommendations "
    "only as non-binding research for human review."
)


class AIProviderError(RuntimeError):
    """模型不可用、配置无效或响应不符合预期。"""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class OpenAIConfig:
    api_key: str
    model: str
    timeout_seconds: float = 20.0
    max_output_tokens: int = 1200
    max_input_characters: int = 20000

    @classmethod
    def from_env(cls, environ=None) -> "OpenAIConfig | None":
        env = os.environ if environ is None else environ
        provider = str(env.get("AI_PROVIDER", "disabled")).strip().lower()
        enabled = str(env.get("AI_ENABLED", "false")).strip().lower()
        if provider != "openai" or enabled not in {"1", "true", "yes"}:
            return None

        api_key = str(env.get("OPENAI_API_KEY", "")).strip()
        model = str(env.get("OPENAI_MODEL", "")).strip()
        if not api_key or not model:
            raise AIProviderError(
                "AI已启用，但OPENAI_API_KEY或OPENAI_MODEL未配置"
            )

        def bounded_number(name: str, default: float, minimum: float, maximum: float):
            raw = env.get(name, default)
            try:
                value = float(raw)
            except (TypeError, ValueError):
                raise AIProviderError(f"{name}配置无效") from None
            if not minimum <= value <= maximum:
                raise AIProviderError(f"{name}超出允许范围")
            return value

        timeout = bounded_number("AI_TIMEOUT_SECONDS", 20, 1, 60)
        output_tokens = int(bounded_number(
            "AI_MAX_OUTPUT_TOKENS", 1200, 1, 4000
        ))
        input_chars = int(bounded_number(
            "AI_MAX_INPUT_CHARACTERS", 20000, 1, 100000
        ))
        return cls(
            api_key=api_key,
            model=model,
            timeout_seconds=timeout,
            max_output_tokens=output_tokens,
            max_input_characters=input_chars,
        )


class OpenAIResearchProvider:
    """只返回文本的 OpenAI Responses API 客户端。"""

    def __init__(self, config: OpenAIConfig, *, client: Any = None):
        if not isinstance(config, OpenAIConfig):
            raise TypeError("config必须是OpenAIConfig")
        self._config = config
        self._client = client or httpx.Client(timeout=config.timeout_seconds)

    @classmethod
    def from_env(cls, *, client=None):
        config = OpenAIConfig.from_env()
        if config is None:
            return None
        return cls(config, client=client)

    def analyze(self, prompt: str) -> dict:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt必须是非空字符串")
        if len(prompt) > self._config.max_input_characters:
            raise ValueError("prompt超过AI_MAX_INPUT_CHARACTERS限制")

        payload = {
            "model": self._config.model,
            "instructions": RESEARCH_ONLY_INSTRUCTIONS,
            "input": prompt,
            "max_output_tokens": self._config.max_output_tokens,
            "store": False,
        }
        started = time.perf_counter()
        try:
            response = self._client.post(
                OPENAI_RESPONSES_URL,
                headers={
                    "Authorization": f"Bearer {self._config.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self._config.timeout_seconds,
            )
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException:
            raise AIProviderError("AI请求超时", retryable=True) from None
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise AIProviderError(f"AI服务返回HTTP {status}", retryable=(status == 429 or status >= 500)) from None
        except (httpx.HTTPError, ValueError):
            raise AIProviderError("AI网络请求或响应解析失败", retryable=True) from None

        if not isinstance(data, dict):
            raise AIProviderError("AI响应格式无效")

        text = data.get("output_text")
        if not isinstance(text, str) or not text.strip():
            chunks = []
            for item in data.get("output", []) if isinstance(data, dict) else []:
                if not isinstance(item, dict):
                    continue
                for content in item.get("content", []):
                    if (
                        isinstance(content, dict)
                        and content.get("type") == "output_text"
                        and isinstance(content.get("text"), str)
                    ):
                        chunks.append(content["text"])
            text = "\n".join(chunks)
        if not isinstance(text, str) or not text.strip():
            raise AIProviderError("AI响应没有可用文本")

        usage = data.get("usage", {}) if isinstance(data, dict) else {}
        if not isinstance(usage, dict):
            usage = {}
        latency_ms = (time.perf_counter() - started) * 1000
        return {
            "status": "success",
            "provider": "openai",
            "latency_ms": round(latency_ms, 3),
            "model": self._config.model,
            "text": text.strip(),
            "usage": {
                "input_tokens": usage.get("input_tokens"),
                "output_tokens": usage.get("output_tokens"),
                "total_tokens": usage.get("total_tokens"),
            },
            "research_only": True,
            "trading_authorized": False,
            "automatic_strategy_update": False,
        }

    def close(self):
        close = getattr(self._client, "close", None)
        if callable(close):
            close()
