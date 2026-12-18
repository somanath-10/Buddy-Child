import json
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from child_ai.evaluation.dataset import (
    freeze_dataset,
    load_dataset,
    parse_dataset,
    verify_successor,
)
from common.experience import canonical


def row(index, *, day):
    return {
        "observation_id": f"observation_{index:032x}",
        "group_id": f"group_{day:032x}",
        "decision_at": f"2026-01-{day:02d}T00:00:00Z",
        "decision_watermark": 0,
        "task_type": "regression_test",
        "complexity": "low",
        "environment": "synthetic",
        "agent_major_version": 1,
        "strategy_catalog_version": 1,
        "selector_version": 1,
        "verification_rule_version": 1,
        "strategy_id": "test_first",
        "strategy_version": 1,
        "latency_ms": 13,
        "cost_microunits": 11,
    }


def vote(index, seq, *, day, label="success", revision=0):
    return {
        "observation_id": f"observation_{index:032x}",
        "revision": revision,
        "seq": seq,
        "committed_at": f"2026-01-{day:02d}T12:00:00Z",
        "label": label,
        "verification_rule_version": 1,
        "test_passed": None if label == "tombstone" else label == "success",
        "criteria_passed": None if label == "tombstone" else True,
        "security_passed": None if label == "tombstone" else True,
    }


def sample():
    return {
        "schema_version": 1,
        "dataset_id": "dataset_" + "a" * 32,
        "dataset_revision": 1,
        "parent_manifest_sha256": None,
        "seed": 2026,
        "provenance": "deterministic_synthetic_fixture",
        "scope": "offline_synthetic_L0",
        "stream_id": "stream_" + "b" * 32,
        "train_before": "2026-01-07T00:00:00Z",
        "validation_before": "2026-01-14T00:00:00Z",
        "frozen_at": "2026-01-22T00:00:00Z",
        "rows": [
            row(1, day=2),
            row(2, day=2),
            {**row(3, day=8), "decision_watermark": 1},
            {**row(4, day=15), "decision_watermark": 2},
        ],
        "verdicts": [vote(1, 1, day=3), vote(3, 2, day=9), vote(4, 3, day=15)],
    }


def parse(obj):
    raw, digest = freeze_dataset(obj)
    return parse_dataset(raw, expected_sha256=digest)


@pytest.mark.gate("P11-T01")
@pytest.mark.gate("P11-T06")
def test_frozen_grouped_split_and_stable_seal(tmp_path, record_property):
    source = sample()
    raw, expected = freeze_dataset(source)
    assert freeze_dataset(deepcopy(source)) == (raw, expected)
    assert raw == canonical(json.loads(raw)) and expected == sha256(raw).hexdigest()
    destination = tmp_path / "frozen-fixture.json"
    destination.write_bytes(raw)
    dataset = load_dataset(destination, expected_sha256=expected)
    assert len(dataset.train) == 2 and len(dataset.validation) == len(dataset.holdout) == 1
    assert dataset.train[0].group_id == dataset.train[1].group_id
    assert dataset.final_label(dataset.train[1]) is None
    assert dataset.label_as_of(dataset.train[0], datetime(2026, 1, 3, 12, tzinfo=UTC)) is None
    assert (
        dataset.label_as_of(dataset.train[0], dataset.validation[0].decision_at, watermark=0)
        is None
    )
    assert (
        dataset.label_as_of(dataset.train[0], dataset.validation[0].decision_at).label == "success"
    )
    source["rows"][0]["strategy_id"] = "inspect_first"
    assert dataset.train[0].strategy_id == "test_first"
    with pytest.raises(ValueError, match="DIGEST"):
        parse_dataset(raw + b"\n", expected_sha256=expected)
    with pytest.raises(ValueError, match="CANONICAL"):
        parse_dataset(raw + b"\n", expected_sha256=sha256(raw + b"\n").hexdigest())
    record_property("frozen_train_validation_holdout_rows", [2, 1, 1])


@pytest.mark.gate("P11-T01")
@pytest.mark.gate("P11-T03")
@pytest.mark.parametrize(
    "problem", ["group", "future_watermark", "dup_id", "private_fields", "bad_label"]
)
def test_invalid_dataset_has_no_evaluation_candidate(problem):
    source = sample()
    match problem:
        case "group":
            source["rows"][2]["group_id"] = source["rows"][0]["group_id"]
        case "future_watermark":
            source["rows"][0]["decision_watermark"] = 1
        case "dup_id":
            source["rows"][2]["observation_id"] = source["rows"][0]["observation_id"]
        case "private_fields":
            source["rows"][1]["raw_source"] = "synthetic-marker-not-safe-to-echo"
        case "bad_label":
            source["verdicts"][0]["test_passed"] = False
    with pytest.raises(ValueError, match="^DATASET_") as excluded:
        parse(source)
    assert "synthetic-marker" not in str(excluded.value)


@pytest.mark.gate("P11-T06")
@pytest.mark.gate("P11-T07")
def test_reviewed_revision_is_append_only_and_never_backdates_training(record_property):
    source = sample()
    base = parse(source)
    source.update(
        dataset_revision=2,
        parent_manifest_sha256=base.manifest_sha256,
        frozen_at="2026-01-30T00:00:00Z",
    )
    source["verdicts"].append(vote(1, 4, day=23, label="failure", revision=1))
    source["verdicts"].append(vote(3, 5, day=24, label="tombstone", revision=1))
    successor = parse(source)
    verify_successor(base, successor)
    assert successor.manifest_sha256 != base.manifest_sha256
    assert base.final_label(base.train[0]).label == "success"
    assert successor.final_label(successor.train[0]).label == "failure"
    assert successor.final_label(successor.validation[0]).label == "tombstone"
    holdout_at = successor.holdout[0].decision_at
    assert successor.label_as_of(successor.train[0], holdout_at, watermark=2).label == "success"
    forged = deepcopy(source)
    forged["rows"][0]["strategy_id"] = "baseline_first"
    with pytest.raises(ValueError, match="LINEAGE"):
        verify_successor(base, parse(forged))
    forged = deepcopy(source)
    forged["verdicts"][3]["committed_at"] = "2026-01-16T12:00:00Z"
    with pytest.raises(ValueError, match="LINEAGE"):
        verify_successor(base, parse(forged))
    source["verdicts"].append(vote(3, 6, day=25, label="success", revision=2))
    with pytest.raises(ValueError, match="DATASET_INVALID"):
        parse(source)
    record_property("correction_has_distinct_manifest", True)
    record_property("post_decision_corrections_in_prior_training", 0)
