"""The project entry point reproduces evaluation and paired fixtures end to end."""

import json
import subprocess
import sys
from decimal import ROUND_DOWN, localcontext

import pytest
from conftest import ROOT

from child_ai.evaluation.dataset import load_dataset
from child_ai.evaluation.evaluator import EvaluationPolicy, _paired, _Point, evaluate
from child_ai.release_registry import _sample
from common.experience import canonical


@pytest.mark.gate("P11-T02")
@pytest.mark.gate("P11-T06")
@pytest.mark.e2e
def test_p11_report_cli_matches_frozen_artifacts_and_requires_parent(tmp_path, record_property):
    datasets = ROOT / "evaluations" / "datasets"
    reports = ROOT / "evaluations" / "reports"
    paired = tmp_path / "paired.json"

    def run(version, *, include_parent=False):
        target = tmp_path / f"synthetic-v{version}.json"
        args = [
            sys.executable,
            "scripts/run_evaluation.py",
            "--dataset",
            str(datasets / f"synthetic-v{version}.json"),
            "--sha256-file",
            str(datasets / f"synthetic-v{version}.sha256"),
            "--output",
            str(target),
            "--paired-output",
            str(paired),
            "--drift-output",
            str(tmp_path / f"drift-v{version}.json"),
        ]
        if include_parent:
            args.extend(
                (
                    "--parent-dataset",
                    str(datasets / "synthetic-v1.json"),
                    "--parent-sha256-file",
                    str(datasets / "synthetic-v1.sha256"),
                )
            )
        proc = subprocess.run(args, cwd=ROOT, capture_output=True, timeout=20, check=False)
        return proc, target

    initial, first = run(1)
    assert initial.returncode == 0 and first.read_bytes() == (reports / first.name).read_bytes()
    assert (
        paired.read_bytes()
        == (ROOT / "evaluations" / "baselines" / "paired-fixture-v1.json").read_bytes()
    )
    blocked, unverified = run(2)
    assert blocked.returncode != 0 and not unverified.exists()
    corrected, second = run(2, include_parent=True)
    assert corrected.returncode == 0 and second.read_bytes() == (reports / second.name).read_bytes()
    assert first.read_bytes() != second.read_bytes()
    for version in (1, 2):
        name = f"drift-v{version}.json"
        assert (tmp_path / name).read_bytes() == (reports / name).read_bytes()
    observed = json.loads(paired.read_bytes())
    assert set(observed["verified_passes"].values()) == {observed["eligible_pairs"]} == {23}
    assert observed["model_calls_per_strategy"] == 0
    record_property("canonical_reports_match", 2)
    record_property("paired_identical_task_budget", 23)


@pytest.mark.gate("P11-T02")
@pytest.mark.unit
@pytest.mark.parametrize("revision", [1, 2])
def test_canonical_report_ignores_callers_decimal_context(revision):
    path = ROOT / "evaluations" / "datasets" / f"synthetic-v{revision}.json"
    dataset = load_dataset(path, expected_sha256=path.with_suffix(".sha256").read_text().strip())
    with localcontext(prec=3, rounding=ROUND_DOWN):
        assert (
            canonical(evaluate(dataset))
            == (ROOT / "evaluations" / "reports" / path.name).read_bytes()
        )


@pytest.mark.gate("P11-T02")
@pytest.mark.unit
def test_log_loss_interval_keeps_precision_at_release_screen_boundary():
    # One upper bound is just above 50,000.5 ppm. Rounding the report to 12
    # decimal places first would incorrectly lower the gate input to 50,000.
    points = []
    for group in ("a", "b"):
        candidate = _Point(group, 0.47561447444301275, 1)
        baseline = _Point(group, 0.5, 1)
        points.append((candidate, baseline, baseline))
    paired = _paired(points, 2, seed=123, policy=EvaluationPolicy())
    report_split = {"binary_labels": 2, "paired": paired}
    assert _sample(report_split)["log_loss_delta_ci95"] == 50_001
    assert round(paired["log_loss_delta_ci95"][1], 12) == 0.0500005
