"""受限AI研究worker：队列、预算、脱敏提示与模型路由。"""
from __future__ import annotations

import hashlib
import time
from typing import Any

from backend.ai.provider import AIProviderError
from backend.ai.usage_budget import AIUsageBudget, BudgetError
from backend.ai.sanitizer import validate_safe_research_prompt


class ResearchWorker:
    """一次处理一个任务；可由外部systemd timer/调度器周期调用。

    费率必须由管理员按供应商当前官方价格显式提供，不存在默认估价。
    主备模型均预留最大token成本，避免故障切换导致预算漏记。
    """

    def __init__(
        self,
        *,
        queue,
        budget: AIUsageBudget,
        provider,
        worker_id: str,
        monthly_budget_usd,
        price_table: dict[str, dict[str, dict[str, Any]]],
        latency_metrics=None,
        shadow_reviewer=None,
    ):
        if not worker_id or len(worker_id) > 128:
            raise ValueError("worker_id无效")
        self.queue = queue
        self.budget = budget
        self.provider = provider
        self.worker_id = worker_id
        self.monthly_budget_usd = monthly_budget_usd
        self.price_table = price_table
        self.latency_metrics = latency_metrics
        self.shadow_reviewer = shadow_reviewer

    @staticmethod
    def _providers(provider):
        primary = getattr(provider, "primary", provider)
        backup = getattr(provider, "backup", None)
        return [item for item in (primary, backup) if item is not None]

    @staticmethod
    def _provider_config(provider):
        config = getattr(provider, "_config", None)
        if config is None:
            raise BudgetError("模型provider缺少可核算配置")
        config_name = config.__class__.__name__
        name = {"DeepSeekConfig": "deepseek", "KimiConfig": "kimi", "OpenAIConfig": "openai"}.get(config_name)
        if name is None:
            raise BudgetError("模型provider配置类型不受支持")
        return name, config

    @staticmethod
    def _request_id(task_id: str, attempt: int, provider_name: str) -> str:
        digest = hashlib.sha256(
            f"{task_id}:{attempt}:{provider_name}".encode("utf-8")
        ).hexdigest()
        return f"ai-{digest}"

    @staticmethod
    def _actual_usage(result: dict, fallback_input: int, fallback_output: int):
        usage = result.get("usage", {})
        if not isinstance(usage, dict):
            return fallback_input, fallback_output
        input_tokens = usage.get("input_tokens")
        output_tokens = usage.get("output_tokens")
        if (
            isinstance(input_tokens, bool) or not isinstance(input_tokens, int)
            or input_tokens < 0 or input_tokens > 10_000_000
            or isinstance(output_tokens, bool) or not isinstance(output_tokens, int)
            or output_tokens < 0 or output_tokens > 10_000_000
        ):
            return fallback_input, fallback_output
        return input_tokens, output_tokens

    def _reserve_all(self, task):
        prompt_bytes = len(task.prompt.encode("utf-8"))
        if not validate_safe_research_prompt(task.prompt):
            raise BudgetError("任务未通过安全研究提示格式校验")
        reservations = []
        try:
            for provider in self._providers(self.provider):
                name, config = self._provider_config(provider)
                prices = self.price_table.get(name, {}).get(config.model)
                if not isinstance(prices, dict):
                    raise BudgetError(f"{name}/{config.model}缺少管理员配置的token费率")
                request_id = self._request_id(task.task_id, task.attempts, name)
                self.budget.reserve(
                    request_id=request_id,
                    provider=name,
                    model=config.model,
                    input_tokens=prompt_bytes,
                    output_tokens=config.max_output_tokens,
                    input_rate_per_million_usd=prices.get("input_per_million_usd"),
                    output_rate_per_million_usd=prices.get("output_per_million_usd"),
                    monthly_budget_usd=self.monthly_budget_usd,
                )
                reservations.append({
                    "provider": name,
                    "request_id": request_id,
                    "input_tokens": prompt_bytes,
                    "output_tokens": config.max_output_tokens,
                })
            if not reservations:
                raise BudgetError("没有可用模型provider")
            return reservations
        except Exception:
            for item in reservations:
                self.budget.cancel(item["request_id"])
            raise

    def _settle_reservations(self, reservations, result=None, failover=False):
        used_provider = result.get("provider") if isinstance(result, dict) else None
        known_providers = {item["provider"] for item in reservations}
        unknown_provider = result is not None and used_provider not in known_providers
        for item in reservations:
            if result is None or unknown_provider or (failover and item["provider"] != used_provider):
                # 请求是否已计费或主模型失败时的实际usage未知，按完整预留入账。
                self.budget.settle(
                    item["request_id"],
                    input_tokens=item["input_tokens"],
                    output_tokens=item["output_tokens"],
                )
            elif item["provider"] == used_provider:
                input_tokens, output_tokens = self._actual_usage(
                    result, item["input_tokens"], item["output_tokens"]
                )
                self.budget.settle(
                    item["request_id"],
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            else:
                self.budget.cancel(item["request_id"])

    def run_once(self, *, now: float | None = None) -> dict:
        task = self.queue.claim(worker_id=self.worker_id, now=now)
        if task is None:
            return {"status": "idle"}
        reservations = []
        try:
            reservations = self._reserve_all(task)
        except Exception as error:
            for item in reservations:
                self.budget.cancel(item["request_id"])
            self.queue.fail(
                task.task_id, task.lease_token,
                f"budget_or_input_preflight_failed:{type(error).__name__}",
                retryable=False, now=now,
            )
            return {"status": "rejected", "task_id": task.task_id}

        primary_provider = getattr(self.provider, "primary", self.provider)
        primary_config = getattr(primary_provider, "_config", None)
        primary_name = self._provider_config(primary_provider)[0]
        primary_model = getattr(primary_config, "model", "unknown")
        request_started = time.perf_counter()
        try:
            result = self.provider.analyze(task.prompt)
        except Exception as error:
            duration_ms = (time.perf_counter() - request_started) * 1000
            if self.latency_metrics is not None:
                status = "timeout" if isinstance(error, AIProviderError) and "超时" in str(error) else "error"
                self.latency_metrics.record_ai_request(
                    primary_name, duration_ms, model=primary_model, status=status
                )
            self._settle_reservations(reservations, result=None)
            retryable = isinstance(error, AIProviderError) and error.retryable
            self.queue.fail(
                task.task_id, task.lease_token,
                f"provider_call_failed:{type(error).__name__}",
                retryable=retryable, now=now,
            )
            return {"status": "retry" if retryable else "failed", "task_id": task.task_id}

        if not isinstance(result, dict):
            duration_ms = (time.perf_counter() - request_started) * 1000
            if self.latency_metrics is not None:
                self.latency_metrics.record_ai_request(
                    primary_name, duration_ms, model=primary_model, status="error"
                )
            self._settle_reservations(reservations, result=None)
            self.queue.fail(
                task.task_id, task.lease_token,
                "provider_returned_invalid_result",
                retryable=False, now=now,
            )
            return {"status": "rejected", "task_id": task.task_id}

        duration_ms = (time.perf_counter() - request_started) * 1000
        failover_used = bool(result.get("failover", {}).get("used"))
        if self.latency_metrics is not None:
            self.latency_metrics.record_ai_request(
                str(result.get("provider", primary_name)),
                duration_ms,
                model=str(result.get("model", "unknown")),
                status="fallback" if failover_used else "success",
            )
        self._settle_reservations(
            reservations,
            result=result,
            failover=failover_used,
        )
        if (
            result.get("research_only") is not True
            or result.get("trading_authorized") is not False
        ):
            self.queue.fail(
                task.task_id, task.lease_token,
                "provider_result_missing_research_only_guard",
                retryable=False, now=now,
            )
            return {"status": "rejected", "task_id": task.task_id}
        if self.shadow_reviewer is not None:
            try:
                result["shadow_review"] = self.shadow_reviewer.review(
                    task_id=task.task_id, prompt=task.prompt
                )
            except Exception as error:
                # 影子审查故障不能改变主研究结果，也不能触发任何交易动作。
                result["shadow_review"] = {
                    "status": "failed",
                    "reason": type(error).__name__,
                    "research_only": True,
                    "trading_authorized": False,
                    "decision_authorized": False,
                }

        completed = self.queue.complete(
            task.task_id, task.lease_token, result, now=now
        )
        return {
            "status": "completed" if completed else "lease_lost",
            "task_id": task.task_id,
            "provider": result.get("provider"),
            "model": result.get("model"),
        }
