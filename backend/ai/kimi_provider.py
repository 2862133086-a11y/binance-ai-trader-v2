"""受限 Moonshot Kimi Chat Completions API 适配器。"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

import httpx

from backend.ai.provider import AIProviderError, RESEARCH_ONLY_INSTRUCTIONS

MOONSHOT_CHAT_URL = "https://api.moonshot.ai/v1/chat/completions"


@dataclass(frozen=True)
class KimiConfig:
    api_key: str
    model: str = "kimi-k3.1-pro"
    timeout_seconds: float = 20.0
    max_output_tokens: int = 1200
    max_input_characters: int = 20000


class KimiResearchProvider:
    """固定官方国际端点；无工具调用，仅输出研究文本。"""

    def __init__(self, config: KimiConfig, *, client: Any = None):
        if not isinstance(config, KimiConfig):
            raise TypeError("config必须是KimiConfig")
        if not config.api_key or not config.model:
            raise ValueError("Kimi API key和model不能为空")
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
                MOONSHOT_CHAT_URL,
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
            raise AIProviderError("Kimi请求超时", retryable=True) from None
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise AIProviderError(
                f"Kimi服务返回HTTP {status}",
                retryable=(status == 429 or status >= 500),
            ) from None
        except (httpx.HTTPError, ValueError):
            raise AIProviderError("Kimi网络请求或响应解析失败", retryable=True) from None

        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AIProviderError("Kimi响应缺少choices")
        message = choices[0].get("message")
        output = message.get("content") if isinstance(message, dict) else None
        if not isinstance(output, str) or not output.strip():
            raise AIProviderError("Kimi响应没有可用文本")
        usage = data.get("usage", {})
        if not isinstance(usage, dict):
            usage = {}
        return {
            "status": "success",
            "provider": "kimi",
            "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            "model": data.get("model", self._config.model),
            "text": output.strip(),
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
