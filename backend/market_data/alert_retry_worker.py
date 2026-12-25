"""Bounded, durable retry worker for failed alert notifications.

The caller schedules run_once from its service scheduler; this module never
sleeps, loops forever, or performs any trading/account operation.
"""
from __future__ import annotations

import math
import re

from backend.security.redaction import redact_sensitive_data


class AlertRetryWorker:
    def __init__(self, audit_log, *, actor="alert-retry-worker",
                 lease_seconds=60.0, base_delay_seconds=30.0,
                 maximum_delay_seconds=3600.0):
        if not callable(getattr(audit_log, "claim_due_retries", None)) or not callable(
            getattr(audit_log, "retry_failed", None)
        ) or not callable(getattr(audit_log, "finish_retry_attempt", None)):
            raise ValueError("audit_log不支持持久化告警重试")
        if (not isinstance(actor, str)
                or re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", actor) is None):
            raise ValueError("actor必须是1到64位安全标识")
        for value, name, lower, upper in (
            (lease_seconds, "lease_seconds", 1, 3600),
            (base_delay_seconds, "base_delay_seconds", 1, 3600),
            (maximum_delay_seconds, "maximum_delay_seconds", 1, 86400),
        ):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    or not lower <= float(value) <= upper):
                raise ValueError(f"{name}参数无效")
        if float(maximum_delay_seconds) < float(base_delay_seconds):
            raise ValueError("maximum_delay_seconds不能小于base_delay_seconds")
        self.audit_log = audit_log
        self.actor = actor
        self.lease_seconds = lease_seconds
        self.base_delay_seconds = base_delay_seconds
        self.maximum_delay_seconds = maximum_delay_seconds

    def run_once(self, *, limit=10):
        """Process at most limit due retries; safe for periodic scheduling."""
        claims = self.audit_log.claim_due_retries(
            limit=limit, lease_seconds=self.lease_seconds,
        )
        results = []
        for claim in claims:
            event_id = claim["event_id"]
            try:
                self.audit_log.retry_failed(event_id, actor=self.actor)
            except Exception as error:
                safe_error = str(redact_sensitive_data(
                    f"{type(error).__name__}: {error}"
                ))[:512]
                outcome = self.audit_log.finish_retry_attempt(
                    event_id, delivered=False, error=safe_error,
                    base_delay_seconds=self.base_delay_seconds,
                    maximum_delay_seconds=self.maximum_delay_seconds,
                )
                results.append({**outcome, "error": safe_error})
            else:
                outcome = self.audit_log.finish_retry_attempt(
                    event_id, delivered=True,
                    base_delay_seconds=self.base_delay_seconds,
                    maximum_delay_seconds=self.maximum_delay_seconds,
                )
                results.append(outcome)
        return {
            "status": "success", "claimed": len(claims),
            "processed": len(results), "results": results,
            "delivery_semantics": "at_least_once",
            "warning": ("worker在外部通知成功后、SQLite确认前崩溃时，租约到期后可能重复投递。"
                "通知提供方应使用稳定fingerprint实现幂等；本worker不执行交易操作。"),
        }
