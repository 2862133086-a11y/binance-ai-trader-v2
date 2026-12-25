from backend.ai.kimi_provider import KimiConfig
from backend.ai.shadow_cross_review import ShadowCrossReviewer
from backend.ai.task_queue import ResearchTaskQueue
from backend.ai.usage_budget import AIUsageBudget
from backend.market_data.latency_metrics import LatencyMetrics


class FakeShadowProvider:
    def __init__(self, result=None, error=None):
        self._config = KimiConfig(
            api_key="test-key", model="kimi-test", max_output_tokens=20
        )
        self.result = result
        self.error = error
        self.calls = 0

    def analyze(self, prompt):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def safe_prompt(tmp_path):
    queue = ResearchTaskQueue(str(tmp_path / "queue.sqlite3"))
    task = queue.enqueue_research(
        "分析BTC市场结构",
        {"symbol": "BTCUSDT", "indicators": {"rsi": 52}},
        task_id="safe-task",
        now=100,
    )
    return task.prompt


def test_shadow_review_is_low_frequency_and_budgeted(tmp_path):
    budget = AIUsageBudget(str(tmp_path / "budget.sqlite3"))
    provider = FakeShadowProvider({
        "provider": "kimi",
        "model": "kimi-test",
        "text": "独立审查：证据不足，保持观望",
        "usage": {"input_tokens": 10, "output_tokens": 5},
        "research_only": True,
        "trading_authorized": False,
    })
    metrics = LatencyMetrics()
    reviewer = ShadowCrossReviewer(
        provider=provider,
        budget=budget,
        monthly_budget_usd="1.00",
        price_table={"kimi": {"kimi-test": {
            "input_per_million_usd": "2",
            "output_per_million_usd": "10",
        }}},
        every_n_tasks=2,
        latency_metrics=metrics,
    )
    task_id = next(f"selected-{i}" for i in range(100) if reviewer._selected(f"selected-{i}"))
    outcome = reviewer.review(task_id=task_id, prompt=safe_prompt(tmp_path))
    assert outcome["status"] == "completed"
    assert outcome["trading_authorized"] is False
    assert outcome["decision_authorized"] is False
    assert provider.calls == 1
    assert budget.monthly_usage()["reserved_micros"] == 0
    assert metrics.snapshot()["ai_request_latency"]["kimi:kimi-test"]["statuses"] == {"success": 1}


def test_shadow_review_skips_unsampled_tasks_without_spending(tmp_path):
    budget = AIUsageBudget(str(tmp_path / "budget.sqlite3"))
    provider = FakeShadowProvider({"provider": "kimi"})
    reviewer = ShadowCrossReviewer(
        provider=provider, budget=budget, monthly_budget_usd="1.00",
        price_table={"kimi": {"kimi-test": {
            "input_per_million_usd": "2", "output_per_million_usd": "10",
        }}}, every_n_tasks=7,
    )
    task_id = next(f"skipped-{i}" for i in range(100) if not reviewer._selected(f"skipped-{i}"))
    outcome = reviewer.review(task_id=task_id, prompt=safe_prompt(tmp_path))
    assert outcome["status"] == "skipped"
    assert provider.calls == 0
    assert budget.monthly_usage()["committed_micros"] == 0


def test_shadow_review_fails_closed_without_price(tmp_path):
    budget = AIUsageBudget(str(tmp_path / "budget.sqlite3"))
    provider = FakeShadowProvider({"provider": "kimi"})
    reviewer = ShadowCrossReviewer(
        provider=provider, budget=budget, monthly_budget_usd="1.00",
        price_table={}, every_n_tasks=2,
    )
    task_id = next(f"selected-{i}" for i in range(100) if reviewer._selected(f"selected-{i}"))
    outcome = reviewer.review(task_id=task_id, prompt=safe_prompt(tmp_path))
    assert outcome["status"] == "budget_rejected"
    assert provider.calls == 0


def test_shadow_provider_error_is_charged_at_reserved_maximum(tmp_path):
    budget = AIUsageBudget(str(tmp_path / "budget.sqlite3"))
    provider = FakeShadowProvider(error=RuntimeError("provider failed"))
    reviewer = ShadowCrossReviewer(
        provider=provider, budget=budget, monthly_budget_usd="1.00",
        price_table={"kimi": {"kimi-test": {
            "input_per_million_usd": "2", "output_per_million_usd": "10",
        }}}, every_n_tasks=2,
    )
    task_id = next(f"selected-{i}" for i in range(100) if reviewer._selected(f"selected-{i}"))
    outcome = reviewer.review(task_id=task_id, prompt=safe_prompt(tmp_path))
    assert outcome["status"] == "failed"
    assert budget.monthly_usage()["actual_micros"] > 0
    assert budget.monthly_usage()["reserved_micros"] == 0
