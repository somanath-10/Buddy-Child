"""Human-reviewed release of a scoped synthetic model, never operational authority."""

import argparse
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from child_ai.engine.rank import COMPATIBLE_VERSIONS
from child_ai.evaluation.dataset import (
    MAX_DATASET_BYTES,
    Dataset,
    parse_dataset,
    verify_successor,
)
from child_ai.evaluation.drift import assess_dataset
from child_ai.evaluation.evaluator import evaluate
from child_ai.settings import database_parameters, require_learner_l0, required_secret
from child_ai.snapshots import Snapshot, model_compatibility, observe_activation, staged_model
from child_ai.statistics import Statistic
from common.experience import MAX_SEQ, canonical, digest
from common.strict_json import decode_json

type Review = Literal["approve", "reject", "rollback"]
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_SCOPE = "offline_synthetic_L0"
# Frozen before observing the holdout. These are small synthetic screening
# tolerances, not statistical power or a production performance claim.
RELEASE_POLICY = {
    "min_matched": 12,
    "min_groups": 4,
    "min_coverage_ppm": 750_000,
    "max_brier_upper_ppm": 20_000,
    "max_log_loss_upper_ppm": 50_000,
}
_POLICY_SHA = digest(RELEASE_POLICY)


@dataclass(frozen=True, slots=True)
class Candidate:
    candidate_id: str
    learner_version: str
    evidence_digest: str
    gate_reason: str
    status: str


def _idle(conn: psycopg.Connection[Any]) -> None:
    require_learner_l0()
    if not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("RELEASE_REQUIRES_DEDICATED_CONNECTION")


def _tool_fingerprint() -> str:
    root = Path(__file__).parent
    names = (
        "evaluation/dataset.py",
        "evaluation/drift.py",
        "evaluation/evaluator.py",
        "evaluation/prequential.py",
        "release_registry.py",
    )
    return digest([[name, sha256((root / name).read_bytes()).hexdigest()] for name in names])


def _ppm(value: object) -> int | None:
    if value is None:
        return None
    if (
        not isinstance(value, (int, float))
        or type(value) is bool
        or not isfinite(value)
        or not -32 <= value <= 32
    ):
        raise ValueError("RELEASE_METRIC_INVALID")
    return round(value * 1_000_000)


def _sample(split: dict[str, Any]) -> dict[str, int | None]:
    paired = split["paired"]
    counts = (split["binary_labels"], paired["scored"], paired["groups"])
    if (
        any(type(n) is not int for n in counts)
        or not 0 <= counts[2] <= counts[1] <= counts[0] <= 10000
    ):
        raise ValueError("RELEASE_METRIC_INVALID")
    return {
        "binary_labelled": counts[0],
        "matched": counts[1],
        "groups": counts[2],
        "coverage_ppm": _ppm(paired["coverage"]),
        **{
            metric: _ppm(paired[metric][1]) if paired[metric] is not None else None
            for metric in (
                "brier_delta_ci95",
                "log_loss_delta_ci95",
                "vs_static_brier_delta_ci95",
                "vs_static_log_loss_delta_ci95",
            )
        },
    }


def dataset_statistics(dataset: Dataset, through: int) -> tuple[Statistic, ...]:
    """The exact counters a learner holds after applying this dataset's first events.

    Mirrors learner.adjust_strategy_stats: only the latest review of an outcome
    counts, under its reviewed rule version, and a tombstone removes the trial.
    """
    if type(through) is not int or not 0 <= through <= len(dataset.timeline):
        raise ValueError("RELEASE_WATERMARK_OUTSIDE_DATASET")
    latest = {vote.observation_id: vote for vote in dataset.timeline[:through]}
    counts: dict[tuple[str, str, str, int, int, int, str, int], list[int]] = defaultdict(
        lambda: [0, 0, 0]
    )
    for row in dataset.rows:
        vote = latest.get(row.observation_id)
        if vote is None or vote.label == "tombstone":
            continue
        bucket = counts[
            (
                row.task_type,
                row.complexity,
                row.environment,
                row.agent_major_version,
                row.selector_version,
                vote.verification_rule_version,
                row.strategy_id,
                row.strategy_version,
            )
        ]
        scored = vote.label in ("success", "failure")
        bucket[0] += scored
        bucket[1] += vote.label == "success"
        bucket[2] += not scored
    return tuple(
        Statistic(dataset.stream_id, *key, *values) for key, values in sorted(counts.items())
    )


def _rebuilt_state(dataset: Dataset, watermarks: list[dict[str, Any]]) -> str:
    """Digest in the snapshot manifest's own state format, or a digest that cannot match."""
    if [mark["stream_id"] for mark in watermarks] != [dataset.stream_id]:
        return digest(["stream_mismatch", dataset.stream_id, watermarks])
    through = watermarks[0]["seq"]
    if through > len(dataset.timeline):
        return digest(["watermark_beyond_dataset", len(dataset.timeline), watermarks])
    return digest([watermarks, [asdict(row) for row in dataset_statistics(dataset, through)]])


def _gate(
    *,
    compatible: bool,
    matches_snapshot: bool,
    drift_status: str,
    validation: dict[str, Any],
    holdout: dict[str, Any],
) -> str:
    if not compatible:
        return "incompatible_version"
    if not matches_snapshot:
        return "snapshot_mismatch"
    if any(
        window["matched"] < RELEASE_POLICY["min_matched"]
        or window["groups"] < RELEASE_POLICY["min_groups"]
        or (window["coverage_ppm"] or 0) < RELEASE_POLICY["min_coverage_ppm"]
        for window in (validation, holdout)
    ):
        return "weak_evidence"
    if drift_status != "CLEAR":
        return "dataset_drift"
    for window in (validation, holdout):
        for metric in (
            "brier_delta_ci95",
            "log_loss_delta_ci95",
            "vs_static_brier_delta_ci95",
            "vs_static_log_loss_delta_ci95",
        ):
            upper = window[metric]
            if upper is None:
                return "weak_evidence"
            limit = RELEASE_POLICY[
                "max_brier_upper_ppm" if "brier" in metric else "max_log_loss_upper_ppm"
            ]
            if upper > limit:
                return "weaker_than_baseline"
    return "clear"


def submit_candidate(
    conn: psycopg.Connection[Any],
    version: str,
    *,
    dataset_bytes: bytes,
    dataset_sha256: str,
    parent_dataset: bytes | None = None,
    parent_sha256: str | None = None,
) -> Candidate:
    """Freeze exact evaluation/drift metrics; stand-alone pass claims are not accepted."""
    _idle(conn)
    dataset = parse_dataset(dataset_bytes, expected_sha256=dataset_sha256)
    if dataset.parent_manifest_sha256 is not None:
        if parent_dataset is None or parent_sha256 != dataset.parent_manifest_sha256:
            raise ValueError("RELEASE_REQUIRES_DATASET_PARENT")
        previous = parse_dataset(parent_dataset, expected_sha256=parent_sha256)
        verify_successor(previous, dataset)
    elif parent_dataset is not None or parent_sha256 is not None:
        raise ValueError("UNEXPECTED_DATASET_PARENT")
    manifest, statistics = staged_model(conn, version)
    evaluated_contexts = {
        (
            row.task_type,
            row.complexity,
            row.environment,
            row.agent_major_version,
            row.selector_version,
            row.verification_rule_version,
            row.strategy_id,
            row.strategy_version,
        )
        for row in dataset.holdout
    }
    compatible = (
        manifest["strategy_catalog_version"] == 1
        and [mark["stream_id"] for mark in manifest["watermarks"]] == [dataset.stream_id]
        and bool(statistics)
        and all(
            (
                row.task_type,
                row.complexity,
                row.environment,
                row.agent_major_version,
                row.selector_version,
                row.verification_rule_version,
                row.strategy_id,
                row.strategy_version,
            )
            in evaluated_contexts
            and row.environment == "synthetic"
            and row.strategy_version == 1
            and (row.agent_major_version, row.selector_version, row.verification_rule_version)
            in COMPATIBLE_VERSIONS
            for row in statistics
        )
        and all(row.strategy_catalog_version == 1 for row in dataset.rows)
    )
    report = evaluate(dataset)
    drift = assess_dataset(dataset, report)
    validation, holdout = _sample(report["validation"]), _sample(report["holdout"])
    rebuilt = _rebuilt_state(dataset, manifest["watermarks"])
    reason = _gate(
        compatible=compatible,
        matches_snapshot=rebuilt == manifest["state_sha256"],
        drift_status=drift.status,
        validation=validation,
        holdout=holdout,
    )
    evidence = canonical(
        {
            "schema_version": 1,
            "environment": _SCOPE,
            "learner_version": version,
            "code_sha256": manifest["code_sha256"],
            "config_sha256": manifest["config_sha256"],
            "schema_sha256": manifest["schema_sha256"],
            "snapshot_data_sha256": manifest["data_sha256"],
            "snapshot_state_sha256": manifest["state_sha256"],
            "dataset_state_sha256": rebuilt,
            "strategy_catalog_version": manifest["strategy_catalog_version"],
            "evaluation_version": report["evaluation_version"],
            "evaluation_policy_sha256": report["policy_sha256"],
            "release_policy_sha256": _POLICY_SHA,
            "review_tool_sha256": _tool_fingerprint(),
            "dataset_sha256": dataset.manifest_sha256,
            "dataset_revision": dataset.dataset_revision,
            "parent_dataset_sha256": dataset.parent_manifest_sha256,
            "evaluation_sha256": digest(report),
            "drift_sha256": digest(drift.to_dict()),
            "gate_reason": reason,
            "validation": validation,
            "holdout": holdout,
        }
    )
    checksum = sha256(evidence).hexdigest()
    key = "candidate_" + checksum
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO learner.shadow_candidates(candidate_id,learner_version,evidence,evidence_digest,
                gate_reason) VALUES (%s,%s,%s,%s,%s) ON CONFLICT(candidate_id) DO NOTHING
            """,
            (key, version, evidence.decode(), checksum, reason),
        )
        row = conn.execute(
            """
            SELECT candidate_id,learner_version,evidence_digest,gate_reason,status
            FROM learner.shadow_candidates WHERE candidate_id=%s
            """,
            (key,),
        ).fetchone()
        if row is None:
            raise ValueError("RELEASE_CANDIDATE_MISSING")
        return Candidate(*row)


def review_candidate(
    conn: psycopg.Connection[Any],
    candidate_id: str,
    *,
    expected_digest: str,
    approval_id: UUID,
    expected_generation: int,
    operation: Review = "approve",
) -> Snapshot | None:
    """Record an explicit fixture review and (if approved) observe it after commit."""
    _idle(conn)
    if (
        not _FINGERPRINT.fullmatch(expected_digest)
        or candidate_id != "candidate_" + expected_digest
        or not isinstance(approval_id, UUID)
        or not approval_id.int
        or type(expected_generation) is not int
        or not 0 <= expected_generation <= MAX_SEQ
    ):
        raise ValueError("RELEASE_REVIEW_REQUIRED")
    with conn.transaction():
        source = conn.execute(
            "SELECT evidence FROM learner.shadow_candidates WHERE candidate_id=%s",
            (candidate_id,),
        ).fetchone()
        if source is None or sha256(source[0].encode()).hexdigest() != expected_digest:
            raise ValueError("RELEASE_EVIDENCE_MISMATCH")
        evidence = decode_json(source[0].encode())
        if (
            not isinstance(evidence, dict)
            or evidence.get("release_policy_sha256") != _POLICY_SHA
            or evidence.get("review_tool_sha256") != _tool_fingerprint()
            or any(evidence.get(key) != value for key, value in model_compatibility().items())
        ):
            raise ValueError("RELEASE_INCOMPATIBLE_EVIDENCE")
        row = conn.execute(
            "SELECT * FROM learner.review_candidate(%s,%s,%s,%s,%s)",
            (candidate_id, expected_digest, approval_id, operation, expected_generation),
        ).fetchone()
        if row is None:
            raise ValueError("RELEASE_REVIEW_MISSING")
    if row[1] is None:
        return None
    return observe_activation(conn, row[0], row[1])


def main() -> None:
    require_learner_l0()
    parser = argparse.ArgumentParser(description="Submit a local synthetic L0 candidate for review")
    parser.add_argument("learner_version")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--dataset-sha256", required=True)
    parser.add_argument("--parent", type=Path)
    parser.add_argument("--parent-sha256")
    args = parser.parse_args()
    with args.dataset.open("rb") as artifact:
        dataset = artifact.read(MAX_DATASET_BYTES + 1)
    prior = None
    if args.parent is not None:
        with args.parent.open("rb") as artifact:
            prior = artifact.read(MAX_DATASET_BYTES + 1)
    with psycopg.connect(
        **database_parameters(),
        user="child_snapshot_writer",
        password=required_secret("CHILD_SNAPSHOT_DB_PASSWORD"),
        autocommit=True,
    ) as conn:
        result = submit_candidate(
            conn,
            args.learner_version,
            dataset_bytes=dataset,
            dataset_sha256=args.dataset_sha256,
            parent_dataset=prior,
            parent_sha256=args.parent_sha256,
        )
    print(f"{result.candidate_id} {result.evidence_digest} {result.status} {result.gate_reason}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, psycopg.Error):
        raise SystemExit("learner candidate submission failed") from None
