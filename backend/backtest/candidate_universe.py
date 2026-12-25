"""Frozen candidate-universe evidence for survivorship-bias controls.

This records the complete universe used by a research run. It cannot discover
omitted delisted assets; callers must source the universe independently.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone


_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def _required_text(value, field, maximum=256):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValueError(f"{field}必须是非空字符串且长度不超过{maximum}")
    return value.strip()


def freeze_candidate_universe(
    candidate_ids,
    *,
    dataset_sha256,
    as_of_utc,
    source,
    inclusion_rule,
    excluded_candidate_ids=(),
):
    """Create a deterministic, immutable-by-convention candidate-pool snapshot."""
    if not isinstance(candidate_ids, (list, tuple, set)) or not candidate_ids:
        raise ValueError("candidate_ids必须是非空列表、元组或集合")
    normalized = sorted({
        _required_text(item, "candidate_id", 128)
        for item in candidate_ids
    })
    if len(normalized) != len(candidate_ids):
        raise ValueError("candidate_ids不能包含重复项")
    if not isinstance(excluded_candidate_ids, (list, tuple, set)):
        raise ValueError("excluded_candidate_ids必须是列表、元组或集合")
    excluded = sorted({
        _required_text(item, "excluded_candidate_id", 128)
        for item in excluded_candidate_ids
    })
    if len(excluded) != len(excluded_candidate_ids):
        raise ValueError("excluded_candidate_ids不能包含重复项")
    if set(normalized) & set(excluded):
        raise ValueError("候选池与排除列表不能重叠")

    if not isinstance(dataset_sha256, str) or not _HASH_RE.fullmatch(dataset_sha256):
        raise ValueError("dataset_sha256必须是64位小写SHA-256")
    timestamp = _required_text(as_of_utc, "as_of_utc", 64)
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("as_of_utc必须是带时区的ISO-8601时间") from None
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError("as_of_utc必须使用UTC时区")
    source = _required_text(source, "source", 512)
    inclusion_rule = _required_text(inclusion_rule, "inclusion_rule", 1024)

    payload = {
        "schema_version": 1,
        "candidate_ids": normalized,
        "excluded_candidate_ids": excluded,
        "dataset_sha256": dataset_sha256,
        "as_of_utc": parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "source": source,
        "inclusion_rule": inclusion_rule,
    }
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    return {
        **payload,
        "candidate_count": len(normalized),
        "excluded_count": len(excluded),
        "universe_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "survivorship_bias_control": "frozen_universe_snapshot",
        "survivorship_bias_corrected": False,
        "caller_must_include_delisted_and_inactive_assets": True,
    }


def validate_candidate_universe(snapshot, candidate_ids, *, dataset_sha256):
    """Fail closed unless the exact frozen universe and dataset are reused."""
    if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1:
        raise ValueError("候选池快照格式或版本无效")
    expected_hash = snapshot.get("universe_sha256")
    if not isinstance(expected_hash, str) or not _HASH_RE.fullmatch(expected_hash):
        raise ValueError("候选池快照哈希无效")
    rebuilt = freeze_candidate_universe(
        snapshot.get("candidate_ids"),
        dataset_sha256=snapshot.get("dataset_sha256"),
        as_of_utc=snapshot.get("as_of_utc"),
        source=snapshot.get("source"),
        inclusion_rule=snapshot.get("inclusion_rule"),
        excluded_candidate_ids=snapshot.get("excluded_candidate_ids", ()),
    )
    if rebuilt["universe_sha256"] != expected_hash:
        raise ValueError("候选池快照内容与哈希不一致")
    if (
        snapshot.get("candidate_count") != rebuilt["candidate_count"]
        or snapshot.get("excluded_count") != rebuilt["excluded_count"]
    ):
        raise ValueError("候选池快照计数与实际内容不一致")
    if dataset_sha256 != snapshot.get("dataset_sha256"):
        raise ValueError("数据集哈希与冻结候选池不一致")
    if not isinstance(candidate_ids, (list, tuple, set)):
        raise ValueError("candidate_ids必须是列表、元组或集合")
    supplied = sorted({
        _required_text(item, "candidate_id", 128)
        for item in candidate_ids
    })
    if len(supplied) != len(candidate_ids) or supplied != snapshot["candidate_ids"]:
        raise ValueError("实验候选集合与冻结候选池不一致")
    return {
        "status": "valid",
        "universe_sha256": expected_hash,
        "candidate_count": rebuilt["candidate_count"],
        "deployment_authorized": False,
        "warning": (
            "冻结候选池只能防止实验期间静默增删候选；不能证明源池完整，"
            "必须由调用方纳入退市、停牌、下架及失活资产并保留来源证据。"
        ),
    }
