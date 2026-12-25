"""systemd定时调用的一次性AI研究worker入口。"""
from __future__ import annotations

import json
import os
import sys

from backend.ai.router import build_research_provider
from backend.ai.research_worker import ResearchWorker
from backend.ai.shadow_cross_review import ShadowCrossReviewer
from backend.ai.task_queue import ResearchTaskQueue
from backend.ai.usage_budget import AIUsageBudget
from backend.market_data.latency_metrics import LatencyMetrics


def _price_table(env, primary, fallback, shadow=None):
    table = {}
    names = {primary}
    if fallback:
        names.add(fallback)
    if shadow:
        names.add(shadow)
    model_names = {
        "openai": str(env.get("OPENAI_MODEL", "")).strip(),
        "deepseek": str(env.get("DEEPSEEK_MODEL", "deepseek-flash")).strip(),
        "kimi": str(env.get("MOONSHOT_MODEL", "kimi-k3.1-pro")).strip(),
    }
    for name in names:
        model = model_names.get(name, "")
        if not model:
            continue
        prefix = "MOONSHOT" if name == "kimi" else name.upper()
        input_rate = str(env.get(f"{prefix}_INPUT_PRICE_PER_MILLION_USD", "")).strip()
        output_rate = str(env.get(f"{prefix}_OUTPUT_PRICE_PER_MILLION_USD", "")).strip()
        if input_rate and output_rate:
            table.setdefault(name, {})[model] = {
                "input_per_million_usd": input_rate,
                "output_per_million_usd": output_rate,
            }
    return table


def main() -> int:
    env = os.environ
    enabled = str(env.get("AI_ENABLED", "false")).strip().lower()
    if enabled not in {"1", "true", "yes"}:
        print(json.dumps({"status": "disabled"}))
        return 0

    provider = None
    try:
        provider = build_research_provider(env)
        if provider is None:
            raise RuntimeError("AI provider未启用")
        primary = str(
            env.get("AI_PRIMARY_PROVIDER", env.get("AI_PROVIDER", "disabled"))
        ).strip().lower()
        fallback = str(env.get("AI_FALLBACK_PROVIDER", "")).strip().lower()
        shadow = str(env.get("AI_SHADOW_PROVIDER", "")).strip().lower()
        database = str(
            env.get("AI_RESEARCH_DB_PATH", "/var/lib/binance-ai-research/research.sqlite3")
        ).strip()
        monthly_budget = str(env.get("AI_MONTHLY_BUDGET_USD", "")).strip()
        if not monthly_budget:
            raise RuntimeError("缺少AI_MONTHLY_BUDGET_USD，拒绝运行")
        queue = ResearchTaskQueue(database)
        budget = AIUsageBudget(database)
        latency_metrics = LatencyMetrics()
        price_table = _price_table(env, primary, fallback, shadow)
        shadow_provider = getattr(provider, "shadow_reviewer_provider", None)
        shadow_reviewer = None
        if shadow_provider is not None:
            try:
                every_n = int(env.get("AI_SHADOW_REVIEW_EVERY_N", "10"))
            except (TypeError, ValueError):
                raise RuntimeError("AI_SHADOW_REVIEW_EVERY_N必须是整数") from None
            shadow_reviewer = ShadowCrossReviewer(
                provider=shadow_provider,
                budget=budget,
                monthly_budget_usd=monthly_budget,
                price_table=price_table,
                every_n_tasks=every_n,
                latency_metrics=latency_metrics,
            )
        worker = ResearchWorker(
            queue=queue,
            budget=budget,
            provider=provider,
            worker_id=str(env.get("AI_WORKER_ID", "ai-research-worker")),
            monthly_budget_usd=monthly_budget,
            price_table=price_table,
            latency_metrics=latency_metrics,
            shadow_reviewer=shadow_reviewer,
        )
        outcomes = []
        max_tasks = int(env.get("AI_WORKER_MAX_TASKS_PER_RUN", "3"))
        if not 1 <= max_tasks <= 10:
            raise RuntimeError("AI_WORKER_MAX_TASKS_PER_RUN必须在1到10之间")
        for _ in range(max_tasks):
            outcome = worker.run_once()
            outcomes.append(outcome)
            if outcome["status"] in {"idle", "retry", "failed"}:
                break
        print(json.dumps({
            "status": "ok",
            "outcomes": outcomes,
            "latency": latency_metrics.snapshot(),
        }, ensure_ascii=False))
        return 0
    except Exception as error:
        # 不输出异常正文，避免第三方SDK意外回显凭据或请求内容。
        print(json.dumps({
            "status": "error",
            "error_type": type(error).__name__,
        }), file=sys.stderr)
        return 1
    finally:
        if provider is not None:
            close = getattr(provider, "close", None)
            if callable(close):
                close()


if __name__ == "__main__":
    raise SystemExit(main())
