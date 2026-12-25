"""AI费用预算账本测试；不访问模型服务。"""
import threading

import pytest

from backend.ai.usage_budget import AIUsageBudget, BudgetError


def new_budget(tmp_path):
    return AIUsageBudget(str(tmp_path / "ai-budget.sqlite3"))


def reserve(budget, request_id, *, now=1, monthly_budget="1.00", tokens=100):
    return budget.reserve(
        request_id=request_id,
        provider="deepseek",
        model="deepseek-flash",
        input_tokens=tokens,
        output_tokens=100,
        input_rate_per_million_usd="0.5",
        output_rate_per_million_usd="1.0",
        monthly_budget_usd=monthly_budget,
        now=now,
    )


def test_reservation_is_idempotent_and_counts_against_monthly_cap(tmp_path):
    budget = new_budget(tmp_path)
    first = reserve(budget, "r1", monthly_budget="0.0002")
    again = reserve(budget, "r1", monthly_budget="0.0002")
    assert first == again
    assert first["status"] == "reserved"
    usage = budget.monthly_usage(now=2)
    assert usage["reserved_micros"] == 150
    with pytest.raises(BudgetError, match="预算不足"):
        reserve(budget, "r2", monthly_budget="0.0002")


def test_settlement_reconciles_actual_usage_and_is_idempotent(tmp_path):
    budget = new_budget(tmp_path)
    reserve(budget, "r1")
    settled = budget.settle("r1", input_tokens=120, output_tokens=80, now=2)
    assert settled["status"] == "settled"
    assert settled["actual_micros"] == 140
    assert budget.settle("r1", input_tokens=120, output_tokens=80, now=3) == settled
    with pytest.raises(BudgetError, match="不一致"):
        budget.settle("r1", input_tokens=121, output_tokens=80, now=3)


def test_actual_overrun_is_recorded_and_blocks_future_reservations(tmp_path):
    budget = new_budget(tmp_path)
    reserve(budget, "r1", monthly_budget="0.0002", tokens=10)
    budget.settle("r1", input_tokens=100, output_tokens=100, now=2)
    usage = budget.monthly_usage(now=3)
    assert usage["actual_micros"] == 150
    assert usage["budget_limit_micros"] == 200
    assert usage["over_budget"] is False
    with pytest.raises(BudgetError):
        reserve(budget, "r2", now=4, monthly_budget="0.0002", tokens=10)


def test_cancel_releases_reservation(tmp_path):
    budget = new_budget(tmp_path)
    reserve(budget, "r1", monthly_budget="0.0002", tokens=10)
    assert budget.cancel("r1", now=2)
    assert not budget.cancel("r1", now=3)
    assert budget.monthly_usage(now=4)["committed_micros"] == 0


def test_request_id_conflict_and_invalid_rates_fail_closed(tmp_path):
    budget = new_budget(tmp_path)
    reserve(budget, "r1")
    with pytest.raises(BudgetError, match="不同预算参数"):
        reserve(budget, "r1", tokens=101)
    with pytest.raises(ValueError):
        budget.reserve(
            request_id="bad", provider="openai", model="m",
            input_tokens=1, output_tokens=1,
            input_rate_per_million_usd="-1",
            output_rate_per_million_usd="1",
            monthly_budget_usd="1",
        )


def test_concurrent_reservations_cannot_exceed_budget(tmp_path):
    budget = new_budget(tmp_path)
    barrier = threading.Barrier(2)
    outcomes = []

    def worker(request_id):
        barrier.wait()
        try:
            reserve(budget, request_id, monthly_budget="0.0002", tokens=100)
            outcomes.append("reserved")
        except BudgetError:
            outcomes.append("rejected")

    threads = [threading.Thread(target=worker, args=(key,)) for key in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["rejected", "reserved"]



def test_monthly_budget_cannot_be_raised_per_request(tmp_path):
    budget = new_budget(tmp_path)
    reserve(budget, "r1", monthly_budget="0.0002", tokens=10)
    with pytest.raises(BudgetError, match="预算上限已锁定"):
        reserve(budget, "r2", monthly_budget="100")



def test_usage_reports_overrun_when_actual_usage_exceeds_reserved_cap(tmp_path):
    budget = new_budget(tmp_path)
    reserve(budget, "r1", monthly_budget="0.0002", tokens=10)
    budget.settle("r1", input_tokens=200, output_tokens=200, now=2)
    usage = budget.monthly_usage(now=3)
    assert usage["over_budget"] is True
    assert usage["committed_micros"] > usage["budget_limit_micros"]



def test_monthly_budget_hard_ceiling_cannot_be_overridden_by_environment(tmp_path):
    budget = new_budget(tmp_path)
    with pytest.raises(BudgetError, match="硬上限16.00 USD"):
        reserve(budget, "too-large", monthly_budget="16.01")
