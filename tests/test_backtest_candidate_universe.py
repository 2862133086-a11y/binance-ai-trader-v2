import pytest

from backend.backtest.candidate_universe import (
    freeze_candidate_universe,
    validate_candidate_universe,
)


DATASET_HASH = "a" * 64


def _snapshot():
    return freeze_candidate_universe(
        ["BTCUSDT", "ETHUSDT", "DELISTEDUSDT"],
        dataset_sha256=DATASET_HASH,
        as_of_utc="2026-12-25T00:00:00Z",
        source="point-in-time exchange instrument archive",
        inclusion_rule="all instruments active or listed during the sample window",
        excluded_candidate_ids=["TESTUSDT"],
    )


def test_frozen_universe_is_deterministic_and_includes_exclusions():
    first = _snapshot()
    second = _snapshot()
    assert first["universe_sha256"] == second["universe_sha256"]
    assert first["candidate_ids"] == ["BTCUSDT", "DELISTEDUSDT", "ETHUSDT"]
    assert first["excluded_candidate_ids"] == ["TESTUSDT"]
    assert first["survivorship_bias_corrected"] is False
    assert first["caller_must_include_delisted_and_inactive_assets"] is True


def test_validation_accepts_exact_candidate_pool_and_dataset():
    result = validate_candidate_universe(
        _snapshot(),
        ["ETHUSDT", "DELISTEDUSDT", "BTCUSDT"],
        dataset_sha256=DATASET_HASH,
    )
    assert result["status"] == "valid"
    assert result["deployment_authorized"] is False


@pytest.mark.parametrize(
    "candidate_ids,dataset_hash",
    [
        (["BTCUSDT", "ETHUSDT"], DATASET_HASH),
        (["BTCUSDT", "ETHUSDT", "DELISTEDUSDT"], "b" * 64),
    ],
)
def test_validation_rejects_universe_or_dataset_drift(candidate_ids, dataset_hash):
    with pytest.raises(ValueError):
        validate_candidate_universe(
            _snapshot(), candidate_ids, dataset_sha256=dataset_hash
        )


def test_snapshot_rejects_duplicates_overlap_and_non_utc_time():
    with pytest.raises(ValueError, match="重复"):
        freeze_candidate_universe(
            ["BTCUSDT", "BTCUSDT"],
            dataset_sha256=DATASET_HASH,
            as_of_utc="2026-12-25T00:00:00Z",
            source="archive",
            inclusion_rule="all",
        )
    with pytest.raises(ValueError, match="不能重叠"):
        freeze_candidate_universe(
            ["BTCUSDT"],
            dataset_sha256=DATASET_HASH,
            as_of_utc="2026-12-25T00:00:00Z",
            source="archive",
            inclusion_rule="all",
            excluded_candidate_ids=["BTCUSDT"],
        )
    with pytest.raises(ValueError, match="UTC"):
        freeze_candidate_universe(
            ["BTCUSDT"],
            dataset_sha256=DATASET_HASH,
            as_of_utc="2026-12-25T08:00:00+08:00",
            source="archive",
            inclusion_rule="all",
        )


def test_validation_detects_snapshot_tampering():
    snapshot = _snapshot()
    snapshot["candidate_ids"] = ["BTCUSDT"]
    with pytest.raises(ValueError, match="哈希"):
        validate_candidate_universe(
            snapshot, ["BTCUSDT"], dataset_sha256=DATASET_HASH
        )


def test_validation_rejects_tampered_candidate_counts():
    snapshot = _snapshot()
    snapshot["candidate_count"] = 999
    with pytest.raises(ValueError, match="计数"):
        validate_candidate_universe(
            snapshot,
            ["BTCUSDT", "ETHUSDT", "DELISTEDUSDT"],
            dataset_sha256=DATASET_HASH,
        )
