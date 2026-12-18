"""P11 reproducible observed-strategy evaluation and correction lineage."""

from copy import deepcopy
from math import log

import pytest
from p11.test_dataset import parse, row, sample, vote

from child_ai.evaluation.dataset import verify_successor
from child_ai.evaluation.evaluator import evaluate, replay_predictions
from common.experience import canonical, digest

pytestmark = [pytest.mark.unit]


def _controlled():
    rows = [row(key, day=2) for key in range(1, 21)]
    validation = {**row(21, day=3), "decision_watermark": 20}
    for key in range(22, 26):
        rows.append(
            {
                **row(key, day=3),
                "group_id": f"group_{key:032x}",
                "decision_at": "2026-01-03T06:00:00Z",
                "decision_watermark": 21,
                "strategy_id": "inspect_first" if key == 24 else "test_first",
                "latency_ms": key,
                "cost_microunits": 2 * key,
            }
        )
    # Each holdout forecast sees the 20 training outcomes and one matured validation
    # outcome, but no holdout outcomes even though they have already been frozen.
    return {
        **sample(),
        "train_before": "2026-01-03T00:00:00Z",
        "validation_before": "2026-01-03T06:00:00Z",
        "rows": rows[:20] + [validation] + rows[20:],
        "verdicts": [
            vote(key, key, day=2, label="success" if key <= 18 else "failure")
            for key in range(1, 21)
        ]
        + [{**vote(21, 21, day=3), "committed_at": "2026-01-03T01:00:00Z"}]
        + [vote(22, 22, day=3), vote(23, 23, day=3, label="failure"), vote(24, 24, day=3)],
    }


@pytest.mark.gate("P11-T02")
def test_p11_t02_frozen_fixture_baselines_and_matched_coverage(record_property):
    dataset = parse(_controlled())
    evaluation = evaluate(dataset)
    assert evaluation["split_counts"] == {"train": 20, "validation": 1, "holdout": 4}
    assert evaluation["dataset_sha256"] == dataset.manifest_sha256
    forecast = [p for p in replay_predictions(dataset) if p.split == "holdout"]
    assert all(p.cutoff_seq == 21 for p in forecast)
    assert all((p.trials, p.successes) == (21, 19) for p in (forecast[0], forecast[1], forecast[3]))
    # The other executed strategy never borrows these outcomes or pretends to win a
    # counterfactual. The missing label also never enters any metric.
    assert forecast[2].candidate is None and forecast[2].empirical is None
    assert all(f.candidate == 20 / 23 for f in (forecast[0], forecast[1], forecast[3]))

    holdout = evaluation["holdout"]
    assert (holdout["binary_labels"], holdout["missing_labels"]) == (3, 1)
    assert (holdout["verified_successes"], holdout["verified_failures"]) == (2, 1)
    assert holdout["static_heuristic_matches"] == 1
    assert holdout["latency_ms"] == {"n": 4, "p50": 23, "p95": 25}
    assert holdout["cost_microunits"] == {"n": 4, "p50": 46, "p95": 50}
    models = holdout["models"]
    p, q = 20 / 23, 19 / 21
    expected_candidate = ((1 - p) ** 2 + p**2) / 2
    expected_empirical = ((1 - q) ** 2 + q**2) / 2
    expected_logloss = -(log(p) + log(1 - p)) / 2
    assert models["static"]["brier"] == 0.25 and models["static"]["coverage"] == 1.0
    assert models["candidate"]["coverage"] == models["empirical"]["coverage"] == 2 / 3
    assert models["candidate"]["brier"] == pytest.approx(expected_candidate)
    assert models["empirical"]["brier"] == pytest.approx(expected_empirical)
    assert models["candidate"]["log_loss"] == pytest.approx(expected_logloss)
    bin_ = models["candidate"]["calibration"][8]
    assert (bin_["count"], bin_["observed_rate"], bin_["mean_prediction"]) == (2, 0.5, p)
    assert sum(bucket["count"] for bucket in models["candidate"]["calibration"]) == 2
    paired = holdout["paired"]
    assert (paired["scored"], paired["groups"]) == (2, 2)
    assert paired["candidate_brier"] == pytest.approx(expected_candidate)
    assert paired["empirical_brier"] == pytest.approx(expected_empirical)
    assert paired["static_brier"] == 0.25
    assert paired["brier_delta"] == pytest.approx(expected_candidate - expected_empirical)
    lo, hi = paired["brier_delta_ci95"]
    assert lo <= paired["brier_delta"] <= hi
    assert paired["vs_static_brier_delta"] == pytest.approx(expected_candidate - 0.25)
    assert "no_causal_claim" in evaluation["limitations"]
    record_property("holdout_binary_and_matched", [3, 2])
    record_property("candidate_and_empirical_brier", [expected_candidate, expected_empirical])
    record_property("candidate_and_empirical_paired_beta_ci_95", [lo, hi])


@pytest.mark.gate("P11-T06")
def test_p11_t06_repeat_report_bytes_but_not_across_reviewed_correction(record_property):
    document = _controlled()
    original = parse(document)
    previous = evaluate(original)
    assert canonical(previous) == canonical(evaluate(parse(deepcopy(document))))
    previous_digest = digest(previous)
    document.update(
        dataset_revision=2,
        parent_manifest_sha256=original.manifest_sha256,
        frozen_at="2026-01-30T00:00:00Z",
    )
    document["verdicts"].extend(
        [
            vote(1, 25, day=23, label="failure", revision=1),
            vote(22, 26, day=23, label="failure", revision=1),
            vote(24, 27, day=24, label="tombstone", revision=1),
        ]
    )
    next_version = parse(document)
    verify_successor(original, next_version)
    revised = evaluate(next_version)
    assert replay_predictions(original) == replay_predictions(next_version)
    assert previous["holdout"]["missing_labels"] == revised["holdout"]["missing_labels"] == 1
    assert previous["holdout"]["tombstones"] == 0
    assert revised["holdout"]["tombstones"] == 1
    assert revised["holdout"]["verified_successes"] == 0
    assert (
        previous["holdout"]["models"]["candidate"]["brier"]
        != (revised["holdout"]["models"]["candidate"]["brier"])
    )
    assert digest(revised) != previous_digest
    assert revised["dataset_sha256"] != previous["dataset_sha256"]
    assert revised["dataset_revision"] == 2
    assert canonical(revised) == canonical(evaluate(parse(deepcopy(document))))
    assert previous_digest == digest(evaluate(original))
    record_property("unmodified_historical_forecasts", len(replay_predictions(original)))
    record_property("each_revision_report_is_deterministic", True)


@pytest.mark.gate("P11-T02")
def test_p11_t02_no_candidate_metric_when_evidence_insufficient():
    result = evaluate(parse(sample()))
    model = result["holdout"]["models"]["candidate"]
    assert model["scored"] == 0 and model["coverage"] == 0.0
    assert model["brier"] is model["log_loss"] is model["brier_ci95"] is None
    assert result["holdout"]["paired"]["brier_delta"] is None
