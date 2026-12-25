"""受限 DeepSeek Chat Completions API 适配器。"""
from __future__ import annotations

from dataclasses import dataclass
import os
import time
from typing import Any

import httpx

from backend.ai.provider import AIProviderError, RESEARCH_ONLY_INSTRUCTIONS

DEEPSEEK_CHAT_URL = "https://api.deepseek.com/chat/completions"


@dataclass(frozen=True)
class DeepSeekConfig:
    api_key: str
    model: str = "deepseek-flash"
    timeout_seconds: float = 20.0
    max_output_tokens: int = 1200
    max_input_characters: int = 20000


class DeepSeekResearchProvider:
    """只返回文本的 DeepSeek 客户端，不启用工具调用。"""

    def __init__(self, config: DeepSeekConfig, *, client: Any = None):
        if not isinstance(config, DeepSeekConfig):
            raise TypeError("config必须是DeepSeekConfig")
        self._config = config
        self._client = client or httpx.Client(timeout=config.timeout_seconds)

    def analyze(self, prompt: str) -> dict:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt必须是非空字符串")
        if len(prompt) > self._config.max_input_characters:
            raise ValueError("prompt超过AI_MAX_INPUT_CHARACTERS限制")

        payload = {
            "model": self._config.model,
            "messages": [
                {"role": "system", "content": RESEARCH_ONLY_INSTRUCTIONS},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": self._config.max_output_tokens,
            "stream": False,
        }
        started = time.perf_counter()
        try:
            response = self._client.post(
                DEEPSEEK_CHAT_URL,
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
            raise AIProviderError("DeepSeek请求超时", retryable=True) from None
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise AIProviderError(
                f"DeepSeek服务返回HTTP {status}",
                retryable=(status == 429 or status >= 500),
            ) from None
        except (httpx.HTTPError, ValueError):
            raise AIProviderError("DeepSeek网络请求或响应解析失败", retryable=True) from None

        if not isinstance(data, dict):
            raise AIProviderError("DeepSeek响应格式无效")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AIProviderError("DeepSeek响应缺少choices")
        message = choices[0].get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise AIProviderError("DeepSeek响应没有可用文本")

        usage = data.get("usage", {})
        if not isinstance(usage, dict):
            usage = {}
        latency_ms = (time.perf_counter() - started) * 1000
        return {
            "status": "success",
            "provider": "deepseek",
            "latency_ms": round(latency_ms, 3),
            "model": data.get("model", self._config.model),
            "text": text.strip(),
            "usage": {
                "input_tokens": usage.get("prompt_tokens"),
                "output_tokens": usage.get("completion_tokens"),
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
