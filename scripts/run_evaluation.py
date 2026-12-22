"""Replay a verified frozen P11 dataset, plus an explicitly separate paired fixture."""

import argparse
import operator
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from random import Random
from typing import Any

from child_ai.engine.rank import RankPolicy
from child_ai.evaluation.dataset import load_dataset, verify_successor
from child_ai.evaluation.drift import DriftPolicy, assess_dataset
from child_ai.evaluation.evaluator import EvaluationPolicy, evaluate
from child_ai.release_registry import RELEASE_POLICY
from common.experience import canonical

CONFIG = Path(__file__).resolve().parents[1] / "configs/learner.evaluation.json"


def installed_policy() -> bytes:
    """The thresholds compiled into the learner; the image never reads a policy file."""
    return canonical(
        {
            "schema_version": 1,
            "scope": "offline_synthetic_L0",
            "model_release_requires_independent_review": True,
            "drift_policy": asdict(DriftPolicy()),
            "evaluation_policy": asdict(EvaluationPolicy()),
            "rank_policy": asdict(RankPolicy()),
            "release_policy": RELEASE_POLICY,
        }
    )


def check_policy(path: Path = CONFIG) -> None:
    """The reviewed file must equal the code. It can never loosen a gate by itself."""
    if path.read_bytes().strip() != installed_policy():
        raise ValueError("EVALUATION_POLICY_MISMATCH")


def paired_arithmetic(seed: int) -> dict[str, Any]:
    """Controlled safe offline comparison; not an estimate for unexecuted strategies."""
    rng = Random(seed)
    cases = [(rng.randint(-200, 200), rng.randint(-200, 200)) for _ in range(24)]
    counts = {"inspect_first": 0, "test_first": 0}
    eligible = 0
    for left, right in cases:
        # A deterministic verifier establishes the same obligation for both
        # strategies. No provider, eval of source, or document lookup is used.
        expected = operator.add(left, right)
        if operator.sub(left, right) == expected:
            # This case cannot distinguish the known faulty operator.
            continue
        eligible += 1
        for strategy in counts:
            checks = 0
            if strategy == "inspect_first":
                assert operator.sub.__name__ == "sub"
                checks += 1
            else:
                assert operator.sub(left, right) != expected
                checks += 1
            approved = operator.add  # Same fixed repair, not a strategy-issued action.
            checks += 1
            actual = approved(left, right)
            checks += 1
            assert checks == 3
            counts[strategy] += int(actual == expected)
    return {
        "schema_version": 1,
        "fixture": "sealed_arithmetic_pair_v1",
        "seed": seed,
        "environment": "synthetic",
        "generated_pairs": len(cases),
        "eligible_pairs": eligible,
        "excluded_indistinguishable_pairs": len(cases) - eligible,
        "deterministic_checks_per_strategy_per_pair": 3,
        "model_calls_per_strategy": 0,
        "verified_passes": counts,
        "limitations": [
            "The strategies share one pre-approved arithmetic repair and deterministic verifier.",
            "This controlled comparison does not estimate real-world counterfactuals or superiority.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--sha256-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--paired-output", type=Path)
    parser.add_argument("--drift-output", type=Path)
    parser.add_argument("--parent-dataset", type=Path)
    parser.add_argument("--parent-sha256-file", type=Path)
    args = parser.parse_args()

    check_policy()
    # The expected digest is external to the data and is never inferred from
    # untrusted bytes when validating a stored dataset.
    expected = args.sha256_file.read_text(encoding="ascii").strip()
    dataset = load_dataset(args.dataset, expected_sha256=expected)
    if dataset.dataset_revision > 1:
        if args.parent_dataset is None or args.parent_sha256_file is None:
            raise ValueError("A corrected dataset needs its separately pinned parent.")
        prior_hash = args.parent_sha256_file.read_text(encoding="ascii").strip()
        verify_successor(load_dataset(args.parent_dataset, expected_sha256=prior_hash), dataset)
    elif args.parent_dataset is not None or args.parent_sha256_file is not None:
        raise ValueError("An original dataset cannot claim a parent.")
    policy = EvaluationPolicy()
    report = evaluate(dataset, policy=policy)
    result = canonical(report)
    drift = (
        canonical(assess_dataset(dataset, report, evaluation_policy=policy).to_dict())
        if args.drift_output
        else None
    )
    args.output.write_bytes(result)
    if args.paired_output:
        args.paired_output.write_bytes(canonical(paired_arithmetic(dataset.seed)))
    if args.drift_output and drift is not None:
        args.drift_output.write_bytes(drift)
    print(f"Frozen dataset: {expected}")
    print(f"Canonical evaluation report: {sha256(result).hexdigest()}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError):
        raise SystemExit("Evaluation input failed validation; no model was published.") from None
