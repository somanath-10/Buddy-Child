"""P11 drift acceptance, validation-only thresholds, and shifted synthetic counterexamples."""

import json
from copy import deepcopy
from datetime import datetime, timedelta

import pytest
from conftest import ROOT

from child_ai.evaluation.dataset import freeze_dataset, load_dataset, parse_dataset
from child_ai.evaluation.drift import DriftPolicy, assess_dataset
from child_ai.evaluation.evaluator import evaluate
from common.advice_auth import utc_time

FIXTURE = ROOT / "evaluations/datasets/synthetic-v1.json"


@pytest.fixture(scope="module")
def frozen():
    sha = FIXTURE.with_suffix(".sha256").read_text().split()[0]
    dataset = load_dataset(FIXTURE, expected_sha256=sha)
    return json.loads(FIXTURE.read_bytes()), dataset


def _sealed(wire):
    payload, digest = freeze_dataset(wire)
    return parse_dataset(payload, expected_sha256=digest)


def _holdout_rows(wire):
    cutoff = datetime.fromisoformat(wire["validation_before"])
    return [row for row in wire["rows"] if datetime.fromisoformat(row["decision_at"]) >= cutoff]


@pytest.mark.gate("P11-T03")
@pytest.mark.gate("P11-T09")
def test_in_scope_label_poisoning_and_population_shift_deny_shadow_release(frozen, record_property):
    wire, clean = frozen
    valid = assess_dataset(clean, evaluate(clean))
    assert valid.status == "CLEAR"
    assert valid.reasons == ()

    poison = deepcopy(wire)
    holdout_ids = {row["observation_id"] for row in _holdout_rows(poison)}
    for verdict in poison["verdicts"]:
        if verdict["observation_id"] in holdout_ids and verdict["label"] == "success":
            verdict.update(label="failure", test_passed=False)
    poisoned = _sealed(poison)
    unsafe = assess_dataset(poisoned, evaluate(poisoned))
    assert poisoned.manifest_sha256 != clean.manifest_sha256
    assert unsafe.status == "ABSTAIN"
    assert unsafe.reasons == ("PREDICTIVE_DEGRADATION",)
    assert unsafe.total_variation == 0
    assert unsafe.brier_degradation > unsafe.brier_limit

    shift = deepcopy(wire)
    for row in _holdout_rows(shift):
        row.update(task_type="patch_preparation", complexity="high")
    shifted = assess_dataset(_sealed(shift))
    assert shifted.status == "ABSTAIN"
    assert "POPULATION_SHIFT" in shifted.reasons
    assert shifted.total_variation == 1
    for other in (unsafe, shifted):
        assert (other.policy_sha256, other.tv_limit, other.brier_limit, other.stale_limit) == (
            valid.policy_sha256,
            valid.tv_limit,
            valid.brier_limit,
            valid.stale_limit,
        )
    record_property("matched_predictions_clean", valid.comparable_predictions)
    record_property("poison_detected_without_context_shift", True)
    record_property("shift_total_variation", shifted.total_variation)
    record_property("validation_limits_unchanged", True)


@pytest.mark.gate("P11-T09")
def test_version_drift_stale_cutoff_and_forged_report_fail_closed(frozen, record_property):
    wire, clean = frozen
    changed = deepcopy(wire)
    holdout = _holdout_rows(changed)
    for row in holdout[:6]:
        row.update(agent_major_version=99, strategy_catalog_version=2, strategy_version=2)
    for row in holdout[6:18]:
        prior = datetime.fromisoformat(row["decision_at"]) - timedelta(days=3)
        row.update(
            snapshot_available_at=utc_time(prior + timedelta(seconds=1)),
            snapshot_data_as_of=utc_time(prior),
            snapshot_watermark=0,
        )
    modified = _sealed(changed)
    genuine_report = evaluate(modified)
    bad = assess_dataset(modified, genuine_report)
    assert bad.status == "ABSTAIN"
    assert bad.incompatible_n == 6
    assert bad.stale_fraction == pytest.approx(12 / len(holdout))
    assert set(bad.reasons) >= {"INCOMPATIBLE_SCOPE", "STALE_OBSERVATIONS"}
    assert bad.to_dict() == assess_dataset(modified).to_dict()

    forged = deepcopy(genuine_report)
    forged["holdout"]["stale_snapshots"] = 0
    with pytest.raises(ValueError, match="^DRIFT_EVIDENCE_INVALID$"):
        assess_dataset(modified, forged)
    with pytest.raises(ValueError, match="^DRIFT_EVIDENCE_INVALID$"):
        assess_dataset(modified, evaluate(clean))
    with pytest.raises(ValueError, match="^DATASET_INVALID$"):
        _sealed({**wire, "schema_version": 2})
    with pytest.raises(ValueError, match="^DRIFT_EVIDENCE_INVALID$"):
        DriftPolicy(tv_floor=float("nan"))
    withheld = assess_dataset(clean, policy=DriftPolicy(min_window_rows=10000))
    assert "INSUFFICIENT_EVIDENCE" in withheld.reasons and withheld.status == "ABSTAIN"
    record_property("incompatible_version_rows", bad.incompatible_n)
    record_property("stale_rows", 12)
    record_property("forged_clean_report_rejected", True)
    record_property("unknown_dataset_schema_rejected", True)
