"""The project entry point reproduces evaluation and paired fixtures end to end."""

import json
import subprocess
import sys

import pytest
from conftest import ROOT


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
