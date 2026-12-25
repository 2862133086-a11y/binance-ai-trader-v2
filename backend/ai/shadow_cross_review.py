"""低频第三模型影子交叉审查；只记录独立意见，不形成交易授权。"""
from __future__ import annotations

import hashlib
import time

from backend.ai.research_worker import ResearchWorker
from backend.ai.sanitizer import validate_safe_research_prompt


class ShadowCrossReviewer:
    """按稳定任务ID做约1/N概率抽样，并使用同一AI费用账本单独预留/结算。

    该哈希抽样不保证每N个任务恰好抽中一个任务。影子结果不投票、不合并为交易信号，
    也不能改变主模型结果或策略状态。
    """

    def __init__(
        self,
        *,
        provider,
        budget,
        monthly_budget_usd,
        price_table,
        every_n_tasks: int = 10,
        latency_metrics=None,
    ):
        if isinstance(every_n_tasks, bool) or not isinstance(every_n_tasks, int) or not 2 <= every_n_tasks <= 1000:
            raise ValueError("every_n_tasks必须在2到1000之间")
        if provider is None:
            raise ValueError("shadow provider不能为空")
        self.provider = provider
        self.budget = budget
        self.monthly_budget_usd = monthly_budget_usd
        self.price_table = price_table
        self.every_n_tasks = every_n_tasks
        self.latency_metrics = latency_metrics

    def _selected(self, task_id: str) -> bool:
        digest = hashlib.sha256(task_id.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") % self.every_n_tasks == 0

    def review(self, *, task_id: str, prompt: str) -> dict:
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128:
            raise ValueError("task_id无效")
        if not isinstance(prompt, str) or not validate_safe_research_prompt(prompt):
            return self._status("rejected", "unsafe_prompt")
        if not self._selected(task_id):
            return self._status("skipped", "sampling_not_selected")

        name, config = ResearchWorker._provider_config(self.provider)
        prices = self.price_table.get(name, {}).get(config.model)
        if not isinstance(prices, dict):
            return self._status("budget_rejected", "missing_price")
        input_tokens = len(prompt.encode("utf-8"))
        output_tokens = config.max_output_tokens
        request_id = "shadow-" + hashlib.sha256(
            f"{task_id}:{name}:{config.model}".encode("utf-8")
        ).hexdigest()
        try:
            self.budget.reserve(
                request_id=request_id,
                provider=name,
                model=config.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                input_rate_per_million_usd=prices.get("input_per_million_usd"),
                output_rate_per_million_usd=prices.get("output_per_million_usd"),
                monthly_budget_usd=self.monthly_budget_usd,
            )
        except Exception:
            return self._status("budget_rejected", "reservation_failed")

        started = time.perf_counter()
        try:
            result = self.provider.analyze(prompt)
        except Exception as error:
            duration_ms = (time.perf_counter() - started) * 1000
            if self.latency_metrics is not None:
                self.latency_metrics.record_ai_request(
                    name, duration_ms, model=config.model, status="error"
                )
            self._settle_max(request_id, input_tokens, output_tokens)
            return self._status("failed", type(error).__name__)

        duration_ms = (time.perf_counter() - started) * 1000
        if (
            not isinstance(result, dict)
            or result.get("research_only") is not True
            or result.get("trading_authorized") is not False
            or not isinstance(result.get("text"), str)
            or not result.get("text", "").strip()
            or result.get("provider") != name
        ):
            if self.latency_metrics is not None:
                self.latency_metrics.record_ai_request(
                    name, duration_ms, model=config.model, status="error"
                )
            self._settle_max(request_id, input_tokens, output_tokens)
            return self._status("rejected", "invalid_shadow_result")

        if self.latency_metrics is not None:
            self.latency_metrics.record_ai_request(
                name, duration_ms, model=str(result.get("model", config.model)),
                status="success"
            )
        used_input, used_output = ResearchWorker._actual_usage(
            result, input_tokens, output_tokens
        )
        self.budget.settle(
            request_id, input_tokens=used_input, output_tokens=used_output
        )
        return {
            "status": "completed",
            "provider": name,
            "model": str(result.get("model", config.model)),
            "text": result["text"].strip(),
            "usage": {"input_tokens": used_input, "output_tokens": used_output},
            "research_only": True,
            "trading_authorized": False,
            "decision_authorized": False,
        }

    def _settle_max(self, request_id, input_tokens, output_tokens):
        self.budget.settle(
            request_id, input_tokens=input_tokens, output_tokens=output_tokens
        )

    @staticmethod
    def _status(status, reason):
        return {
            "status": status,
            "reason": reason,
            "research_only": True,
            "trading_authorized": False,
            "decision_authorized": False,
        }
